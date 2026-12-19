"""Work tool registration through connector, reply storage, dispatch and self-note storage."""
import json
from unittest.mock import Mock, patch

from memorynet import chapters, mcp_list, memory_tools, worklog
from tests.test_build import Base
from tests.test_calls import Talking


class Native(Talking):
    native_memory = True
    records_work = True

    def send(self, prompt, cancelled=None, **options):
        super().send(prompt, cancelled, **options)
        return self.answer(options)


class WorkToolsTests(Base):
    def chat(self):
        self.native = Native('Codex')
        return self.make({'codex': self.native, 'claude': Talking('Claude'), 'gpt': Talking('GPT')})

    def test_space_ticks_alone_decide_tools_skills_and_prompt_sections(self):
        # User 2026-12-05: the saved "work setups" were a second list over the space's ticks; a plugin installed
        # after a setup was saved never reached a round. Now only the ticks on the skills and plugins page count.
        chat = self.chat()
        # An older Leswi left an empty "light review" setup active in the space; it must no longer filter anything.
        chat.net._set_meta('work_configs', json.dumps({'active': '轻量验收', 'saved': {
            '轻量验收': {'tools': [], 'skills': [], 'sections': []}}}, ensure_ascii=False))
        servers = {
            'only-claude': {'when': 'always', 'members': ['claude']},
            'shared-tool': {'when': 'always', 'members': []},
        }
        self.enterContext(patch.object(chat.plugins, 'mcp_servers', return_value=servers))
        prompt = chat.prompt('codex', ['codex'], '核对下一轮', '', [])
        for expected in ('[技能]', 'Leswi 本身装在'):
            self.assertIn(expected, prompt)
        self.assertNotIn('work_config', prompt)

        def answer(options):
            self.assertEqual(set(mcp_list.for_request(self.native)), {'shared-tool'})
            self.assertIn('[技能：画图]', options['tool_session'].run('skill_read', {'name': '画图'}))
            self.assertNotIn('work_config', {t['name'] for t in options['tool_session'].tools})
            return '工具和技能都在'

        self.native.answer = answer
        outcome = chat._timed('codex', prompt, project=str(self.project))
        self.assertEqual(outcome.get('reply'), '工具和技能都在', outcome.get('error'))

    def test_ordinary_prompt_omits_installed_source_and_developer_release_status(self):
        chat = self.chat()
        with (patch('memorynet.paths.ORDINARY', True),
              patch('memorynet.release.is_source', return_value=True),
              patch('memorynet.release.unreleased', return_value=[{}])):
            prompt = chat.prompt('codex', ['codex'], '核对下一轮', '', [], ordinary_chat=True)
        self.assertIn(str(self.project), prompt)
        self.assertNotIn('Leswi 本身装在', prompt)
        self.assertNotIn('发布新版', prompt)

    def test_build_reads_skill_immediately_with_shared_quota_and_real_work_log(self):
        chat = self.chat()
        chat.fetch_rounds = 3
        body = chat.skills.read('画图')
        self.assertIn('[技能：画图]', body)

        def answer(options):
            tools = options['tool_session']
            self.assertEqual(options['project'], str(self.project))
            for n in (1, 2):
                result = tools.run('skill_read', {'name': '画图'})
                self.assertIn(body, result)
                self.assertIn(f'第 {n} 次', result)
            missing = '不存在的测试技能'
            self.assertIn(chat.skills.read(missing), tools.run('skill_read', {'name': missing}))
            self.assertIn('次数用完', tools.run('memory_search', {'query': '测试'}))
            return '读到完整技能后，继续完成动手轮。'

        self.native.answer = answer
        prompt = chat.prompt('codex', ['codex'], '先读技能再做', '', [], builder='codex')
        outcome = chat._timed('codex', prompt, project=str(self.project))
        self.assertEqual(outcome.get('reply'), '读到完整技能后，继续完成动手轮。', outcome.get('error'))
        self.assertEqual((outcome['fetches'], outcome['limit_hits']), (4, 1))
        record = worklog.open_chapter(chat.net, 'codex', f'工{outcome["work_chapter"]}:2', chat.label)
        self.assertIn('翻记录', record)
        self.assertIn('[技能：画图]', record)

    def test_registration_is_validated_and_only_last_valid_handoff_runs_after_storage(self):
        chat = self.chat()
        user = chat.net.record('user', '请核对交棒')
        gate_key = (chat.space_id, 'codex')
        chat._call_gates = {gate_key: {'hop': 1}}
        fallback = Mock(side_effect=AssertionError('registered tools must stay local'))

        def answer(options):
            tools = options['tool_session']
            tools.bind(fallback)
            for args, message in [({'成员': 'x', '做什么': '复核'}, '接收成员不存在或当前不可用：x'),
                                  ({'成员': 'claude'}, '填写成员和要做什么'),
                                  ({'审核结果': '未知'}, '审核结果须填写通过或需修改'),
                                  ({'审核': '单独审', '做什么': '复核'}, '并写一句理由'),
                                  ({'成员': ['codex'], '做什么': '复核'}, '排除作者后为空')]:
                self.assertIn(message, tools.run('handoff', args))
            self.assertIn('已登记', tools.run('handoff', {'成员': 'gpt', '做什么': '先登记'}))
            self.assertIn('已登记', tools.run('handoff', {'成员': ['claude', 'gpt'], '做什么': '复核',
                                                      '审核': '单独审', '理由': '需要复核'}))
            self.assertEqual(chat._call_gates[gate_key], {'hop': 1})
            self.assertFalse(chat.pending_calls)
            self.assertFalse(tools.used_fallback)
            fallback.assert_not_called()
            return '作者回答。<交给>{"成员":[" GPT ","claude"],"做什么":"重复标签"}</交给>'

        self.native.answer = answer
        outcome = chat._timed('codex', '检查登记')
        self.assertNotIn('error', outcome)
        self.assertEqual(outcome['fetches'], 0)
        saved = chat._finish('codex', outcome, user)
        self.assertEqual(chat.net.care_original_text(saved['id']), '作者回答。')
        self.assertFalse(chat.pending_calls)
        with patch.object(chat, '_call_worker_start'):
            chat._wind_down('codex', '', saved, user)
        call = chat.call_queue.get_nowait()
        self.assertEqual((call[0], call[1], call[2]), ('codex', ['claude', 'gpt'], '作者回答。\n\n复核'))
        self.assertEqual((call[6]['tier'], call[6]['rationale']), ('单独审', '需要复核'))
        self.assertTrue(chat.call_queue.empty())

    def test_user_and_review_result_register_before_any_prose_then_apply_to_chain(self):
        chat = self.chat()
        stats = {}
        tools = memory_tools.MemoryTools(chat, 'codex', stats)
        chat.busy['codex'] = {'call_hop': 1, 'progress_kind': 'review', 'return_to': 'claude'}
        self.assertIn('已登记', tools.run('handoff', {'成员': '用户'}))
        self.assertFalse(getattr(chat, '_call_gates', {}))
        reply = chat._finish('codex', dict(stats, reply='请你决定。'), None)
        self.assertEqual(reply['handoff']['reason'], '交给用户等决定')
        self.assertIn('已登记', tools.run('handoff', {'审核结果': '通过'}))
        reply = chat._finish('codex', dict(stats, reply='@用户 已验收。'), None)
        self.assertEqual(reply['handoff']['review_result'], '通过')
        self.assertNotIn('reason', reply['handoff'])
        with patch.object(chat, '_call_worker_start'):
            chat._wind_down('codex', '', reply, None)
        call = chat.call_queue.get_nowait()
        self.assertEqual((call[0], call[1]), ('codex', 'claude'))
        self.assertIn('审核结果：通过', call[2])

    def test_requested_changes_from_an_ordinary_handoff_go_back_to_the_sender(self):
        chat = self.chat()
        chat._stop_calls()
        chat.call_stop.clear()

        def answer(options):
            receipt = options['tool_session'].run('handoff', {'review_result': '需修改', 'what': '拦住旧空间的恢复'})
            self.assertIn('已登记', receipt)
            return '@用户 模拟导入后，旧空间仍会打开。'

        self.native.answer = answer
        with patch.object(chat, '_call_worker_start'):
            chat._take_call('claude', 'codex', '验收这次修改', context={'handoff': True})
            chat._deliver_calls('claude')
            chat._call_round(*chat.call_queue.get_nowait())

        self.assertFalse(chat.call_queue.empty(), 'ordinary handoff did not return requested changes')
        call = chat.call_queue.get_nowait()
        self.assertEqual(call[:2], ('codex', 'claude'))
        self.assertTrue(call[6]['returned'])
        self.assertIn('审核结果：需修改。拦住旧空间的恢复', call[2])
        self.assertTrue(chat.call_queue.empty())

    def test_final_handoff_stops_for_conflicts_malformed_tags_or_existing_gates(self):
        chat = self.chat()
        state = {'call_hop': 0}
        chat.busy['codex'] = state
        args = {'成员': 'claude', '做什么': '复核'}
        other = '<交给>{"成员":"gpt","做什么":"复核"}</交给>'
        user = '<交给>{"成员":"用户"}</交给>'
        for text, hop, relay, held, reason, detail in [
            (other, 0, {}, False, '出错了', '工具和标签指向不同'),
            ('@用户 ' + other, 1, {}, False, '交给用户等决定', '等待用户回话'),
            (user + other, 1, {}, False, '出错了', '每棒只能交给一位'),
            ('<交给>{"成员":"gp', 0, {}, False, '出错了', '没有完整闭合'),
            ('报告', 1, {'问题': '构建失败'}, False, '出错了', '构建失败'),
            ('报告', 1, {'需拍板': True}, False, '交给用户等决定', '本棒需要用户决定'),
            ('报告', 0, {}, True, '交给用户等决定', '项目待确认'),
        ]:
            with self.subTest(text=text, relay=relay, held=held):
                state['call_hop'] = hop
                before = dict(getattr(chat, '_call_gates', {}))
                _, dry = chat._read_handoff('codex', text, registered=args, dry=True)
                self.assertEqual(dry.get('target'), 'claude')
                self.assertEqual(getattr(chat, '_call_gates', {}), before)
                _, final = chat._read_handoff('codex', text, relay, held, registered=args)
                self.assertEqual(final['reason'], reason)
                self.assertIn(detail, final['detail'])
                self.assertNotIn('target', final)

    def test_retry_and_terminal_failure_discard_actions(self):
        chat = self.chat()
        chat.retry_waits = [0]
        user = chat.net.record('user', '测试重试')

        def disconnect(options):
            tools = options['tool_session']
            self.assertIn('已登记', tools.run('handoff', {'成员': 'claude', '做什么': '复核'}))
            self.assertIn('已登记', tools.run('note_self', {'标题': '临时', '内容': '不应写入'}))
            raise RuntimeError('连接断开')

        self.native.answer = lambda options: disconnect(options) if len(self.native.prompts) == 1 else '重试完成。'
        outcome = chat._timed('codex', '测试重试')
        self.assertEqual(outcome['attempts'], 2)
        self.assertNotIn('registered_handoff', outcome)
        self.assertNotIn('registered_notes', outcome)
        reply = chat._finish('codex', outcome, user)
        self.assertFalse(reply['handoff'])
        self.assertFalse(reply['notes'])

        self.native.answer = disconnect
        outcome = chat._timed('codex', '动手轮中断', project=str(self.project))
        self.assertEqual(outcome['attempts'], 1)
        self.assertIn('registered_handoff', outcome)
        self.assertIn('error', chat._finish('codex', outcome, user))
        self.assertTrue(chat.caretaker.wait_idle())
        self.assertFalse(chapters.own_notes(chat.net, 'codex'))
        self.assertFalse(chat.pending_calls)

    def test_notes_use_the_original_owner_filter_and_same_title_write_and_delete_rules(self):
        chat = self.chat()
        user = chat.net.record('user', '测试记忆')
        title = '题' * 40
        chapters.add_note(chat.net, 'claude', title, '别人的同名笔记', user)
        stats = {}
        tools = memory_tools.MemoryTools(chat, 'codex', stats)
        self.assertIn('缺少有效的标题', tools.run('note_self', {'标题': '  ', '内容': '无效'}))
        self.assertIn('错误', tools.run('note_self', {'标题': title, '内容': '', '成员': 'claude'}))
        for body in ('第一份', '字' * 420):
            self.assertIn('已登记', tools.run('note_self', {'标题': ' ' + title + '超长 ', '内容': body}))
        self.assertNotIn('fetches', stats)
        self.assertFalse(chapters.own_notes(chat.net, 'codex'))
        reply = chat._finish('codex', dict(stats, reply='保存。<记忆>{"种类":"事实","标题":"过滤掉","内容":"无"}</记忆>'), user)
        self.assertEqual(reply['notes'], [{'kind': 'self', 'title': title, 'body': '字' * 400}])
        self.assertTrue(chat.caretaker.wait_idle())
        self.assertEqual([row['body'] for row in chapters.own_notes(chat.net, 'codex')], ['字' * 400])
        self.assertIn('已登记', tools.run('note_self', {'标题': title, '内容': ''}))
        drawn = chat._finish('codex', dict(stats, reply='画图。'), user, drawn=[])
        self.assertFalse(drawn['notes'])
        self.assertTrue(chat.caretaker.wait_idle())
        self.assertTrue(chapters.own_notes(chat.net, 'codex'))
        chat._finish('codex', dict(stats, reply='删除这条。'), user)
        self.assertTrue(chat.caretaker.wait_idle())
        self.assertFalse(chapters.own_notes(chat.net, 'codex'))
        self.assertEqual([row['body'] for row in chapters.own_notes(chat.net, 'claude')], ['别人的同名笔记'])

    def test_note_missing_content_preserves_stored_note_and_valid_registration(self):
        chat = self.chat()
        user = chat.net.record('user', '测试漏填记忆内容')
        title = '同名记忆'
        chapters.add_note(chat.net, 'codex', title, '原内容', user)
        stats = {}
        tools = memory_tools.MemoryTools(chat, 'codex', stats)

        result = tools.run('note_self', {'标题': title})
        reply = chat._finish('codex', dict(stats, reply='保存回答。'), user)
        self.assertTrue(chat.caretaker.wait_idle())
        self.assertEqual([row['body'] for row in chapters.own_notes(chat.net, 'codex')], ['原内容'])
        self.assertEqual(result, '错误：记忆项缺少内容，未写入。')
        self.assertNotIn('registered_notes', stats)
        self.assertFalse(reply['notes'])

        stats = {}
        tools = memory_tools.MemoryTools(chat, 'codex', stats)
        self.assertIn('已登记', tools.run('note_self', {'标题': title, '内容': '更新内容'}))
        self.assertEqual(tools.run('note_self', {'标题': title}), result)
        chat._finish('codex', dict(stats, reply='保存有效登记。'), user)
        self.assertTrue(chat.caretaker.wait_idle())
        self.assertEqual([row['body'] for row in chapters.own_notes(chat.net, 'codex')], ['更新内容'])

    def test_home_life_stopped_and_closed_sessions_cannot_register_work_tools(self):
        chat = self.chat()
        self.assertTrue(memory_tools.WORK_ONLY <= memory_tools.NAMES)
        home = memory_tools.MemoryTools(chat, 'codex', home=True)
        with patch.object(chat, 'in_life', return_value=True):
            life = memory_tools.MemoryTools(chat, 'codex')
        self.assertEqual({t['name'] for t in home.tools}, set(memory_tools.LOOKUPS))
        self.assertEqual({t['name'] for t in life.tools}, memory_tools.NAMES - memory_tools.WORK_ONLY)
        for tools in (home, life):
            for name in memory_tools.WORK_ONLY:
                self.assertTrue(tools.run(name, {}).startswith('错误：'))
            self.assertFalse(set(tools.stats) & {'fetches', 'registered_handoff', 'registered_notes'})

        stats = {}
        with memory_tools.work_tools(chat, 'codex', stats, {'memory': 0}) as tools:
            chat._cancel('codex').set()
            with self.assertRaisesRegex(RuntimeError, '已停止'):
                tools.run('handoff', {'成员': '用户'})
        for name in ('handoff', 'note_self'):
            self.assertIn('已经结束', tools.run(name, {}))
        self.assertFalse(stats)

    def test_sent_prompts_and_tools_agree_for_native_plain_and_draw(self):
        chat = self.chat()
        self.native.answer = lambda _: '画或答完了。'
        names = memory_tools.WORK_ONLY
        tags = ('<取记忆>{"技能"', '<交给>', '<记忆>')
        for member, draw in [('codex', False), ('claude', False), ('codex', True)]:
            with self.subTest(member=member, draw=draw):
                if draw:
                    chat.busy[member] = {'drawn': []}
                    prompt = chat.draw_prompt(member, '画一幅测试图', '', '')
                else:
                    prompt = chat.prompt(member, [member], '当场回答', '', [])
                chat.converse(member, prompt)
                connector = chat.members[member]
                sent = str(connector.prompts[-1])
                tools = connector.offered[-1].get('tool_session')
                if member == 'codex' and not draw:
                    self.assertTrue(names <= {t['name'] for t in tools.tools})
                    for tag in tags:
                        self.assertNotIn(tag, sent)
                    for name in names:
                        self.assertIn(name, sent)
                else:
                    self.assertIsNone(tools)
                    for name in names:
                        self.assertNotIn(name, sent)
                    if not draw:
                        for tag in tags:
                            self.assertIn(tag, sent)
