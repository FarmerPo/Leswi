"""Offline work batches. Stop at each provider's transport boundary, before credentials."""
from contextlib import nullcontext
from copy import deepcopy
import json
import threading
import time
from unittest.mock import patch

from memorynet import attachments, build, chatgpt_signin, connector_deepseek as ds, layers, prompt_locale
from memorynet.connector_gpt import GPTConnector
from memorynet.connectors import CLIConnector
from memorynet.member_tasks import branch_usage
from tests.test_attachments import PNG
from tests.test_build import Base
from tests.test_member_tasks import ParallelFixture


class WorkWire(Base):
    def setUp(self):
        super().setUp()
        self.stub_checkpoints()
        self.sent, self.refused = {}, []
        from memorynet import gpt_tools
        respond, loop = chatgpt_signin.respond_with_tools, gpt_tools.tool_loop

        def check(text, run):
            if '[并行结果]' in text or '[并行任务]' in text and '只读，不修改项目' in text:
                # Probe the effective runner, including the memory/catalog wrappers, not just the schema.
                for name, arguments in [('write_file', dict(path='blocked.txt', content='x')),
                                        ('replace_in_file', dict(path='blocked.txt', old='x', new='y')),
                                        ('run_command', dict(command='echo test'))]:
                    reason = run(name, json.dumps(arguments))
                    self.assertIn('不能运行命令' if name == 'run_command' else '只能读', reason)
                self.refused.append('summary' if '[并行结果]' in text else 'branch')

        def responses(prompt, *args, **kw):
            check(prompt, kw['run_tool'])
            return respond(prompt, *args, **kw)

        def completions(messages, request, cancel, run, **kw):
            check(str(messages[-1]), run)
            return loop(messages, request, cancel, run, **kw)

        self.enterContext(patch.object(chatgpt_signin, 'respond_with_tools', responses))
        self.enterContext(patch.object(gpt_tools, 'tool_loop', completions))
        self.release, self.ack = threading.Event(), threading.Event()
        self.arrived = [threading.Event() for _ in range(4)]
        import socket
        connect = socket.socket.connect
        def local_only(sock, addr):
            if addr[0] not in ('127.0.0.1', '::1'):
                raise AssertionError('external request')
            return connect(sock, addr)
        self.enterContext(patch.object(socket.socket, 'connect', local_only))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('external program')))
        self.enterContext(patch.object(chatgpt_signin, '_sent', lambda url, body, usage, model: nullcontext(self.fake(body, usage))))
        self.enterContext(patch.object(chatgpt_signin, '_consume_items', lambda stream, *a, **kw: stream if isinstance(stream, tuple) else (stream, [])))
        self.enterContext(patch.object(ds.APIMember, '_call', lambda _, body, *a: {'role':'assistant', 'content': self.fake(body, ds._receipts.sink)}))

    def fake(self, body, usage):
        turns = body.get('input', body.get('messages'))
        if turns[-1].get('type') == 'function_call_output':
            usage({'input_tokens': 311, 'cached_input_tokens': 101, 'output_tokens': 10}, body['model'])
            self.written.add(turns[-1]['call_id'])
            return '本项已写完。'
        last = str(turns[-1]['content'])
        key = 'report' if '[并行结果]' in last else next((i for i in range(4) if f'[本项任务] 核对分区{i}' in last), 'plan')
        self.sent.setdefault(key, []).append(deepcopy(body))
        if isinstance(key, int):
            self.arrived[key].set()
            if key == 0 and not self.ack.wait(10):
                raise RuntimeError('test did not release receipt')
        usage({'input_tokens': 300, 'cached_input_tokens': 100, 'output_tokens': 7}, body['model'])
        if key == 'plan':
            return '开工。<分工>' + json.dumps(self.plan, ensure_ascii=False) + '</分工>'
        if key == 'report':
            return '核对完毕。'
        if not self.release.wait(10):
            raise RuntimeError('test did not release work')
        if '文件' in self.plan[key]:
            return '', [{'type':'function_call','id':f'fc_{key}', 'call_id': f'write{key}', 'name':'write_file',
                         'arguments':json.dumps(dict(path=f'{key}.txt', content=f'only{key}'))}]
        return f'分区{key}核对完毕。'

    def dispatch(self, member='gpt', count=4, write=False):
        self.written = set()
        connector = GPTConnector('fixture') if member == 'gpt' else ds.APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', ds.CHAT_MODEL, None, vision=True)
        self.room = self.make({member:connector})
        self.enterContext(patch.object(self.room, 'mcp_servers_for', return_value={}))
        self.room.set_mode('free')
        self.room.set_all_power(True)
        self.addCleanup(self.drain)
        self.plan = [{'编号':str(i), '成员':member, '做什么':f'核对分区{i}', **({'文件':[f'{i}.txt']} if write else {'只读':True})} for i in range(count)]
        self.room.send('@' + connector.label + ' 核对数据。' + '共同资料' * 1500 + '共同资料末尾', lane='核查',
                       attachments=[attachments.from_bytes('样品.png', PNG)])
        self.assertTrue(self.arrived[0].wait(5), str(list(self.sent)))

    def drain(self):
        self.ack.set()
        self.release.set()
        until = time.monotonic()+15
        while (self.room.assignment_jobs or self.room.space_holds) and time.monotonic() < until:
            time.sleep(.02)
        self.assertFalse(self.room.assignment_jobs or self.room.space_holds)

    def compare(self, who, count=4, write=False):
        self.dispatch(who, count, write)
        if count == 4:
            self.assertFalse(self.arrived[1].wait(.35))
            self.ack.set()  # First response arrived, but the lead job is still in progress.
        self.assertTrue(all(e.wait(4) for e in self.arrived[:3]))
        self.assertFalse(self.arrived[3].is_set())
        self.drain()
        self.assertCountEqual(self.sent, ['plan', *range(count), 'report'])
        self.assertTrue(all(len(rows)==1 for rows in self.sent.values()))
        key = 'input' if who == 'gpt' else 'messages'
        workers = [self.sent[i][0] for i in range(count)]
        report = self.sent['report'][0]
        def prefix(body):
            turns = deepcopy(body[key])
            if key == 'input':
                turns = turns[:-2 if body is report else -1]
            else:
                turns[-1]['content'].pop()
            return turns
        common = prefix(workers[0])
        self.assertIn('共同资料末尾', str(common))
        self.assertIn('data:image/png', str(common))
        self.assertNotIn('核对分区', str(common))
        self.assertIn('<重发附件>', str(common))  # workers keep the planner's instructions whole
        for body in workers[1:] + ([report] if who == 'gpt' and not write else []):
            self.assertTrue(body['tools'] == workers[0]['tools'], 'different tool definitions')
            self.assertTrue(prefix(body) == common, 'different shared messages')
        if who == 'gpt' and not write:
            self.assertEqual(report[key][-2]['role'], 'developer')
            self.assertIn('<重发附件>', report[key][-2]['content'])
            self.assertNotIn('共同资料末尾', report[key][-2]['content'])
        if write:
            self.assertIn(repr(str(self.project.resolve()))[1:-1], str(common))  # the lead's words, the real project
            task = str(workers[0][key][-1])
            self.assertIn('直接在项目里改', task)
            self.assertIn('[同批其他项]', task)  # she knows what the other branches are doing
            self.assertNotIn('独立副本', task)
            self.assertIn('write_file', str(workers[0]['tools']))
            self.assertEqual(self.written, {f'write{i}' for i in range(count)})
            for i in range(count):
                self.assertEqual((self.project / f'{i}.txt').read_text(encoding='utf8'), f'only{i}')
        # Guarded planners advertise the same tools throughout; none of their grants are copied.
        for body in [*workers, report]:
            self.assertTrue(body['tools'] == self.sent['plan'][0]['tools'], 'not the planner tool list')
        self.assertIn('write_file', str(report['tools']))
        self.assertCountEqual(self.refused, ['summary'] + ([] if write else ['branch'] * count))
        self.assertFalse((self.project / 'blocked.txt').exists())
        eid = self.room.net.db.execute("SELECT id FROM executions WHERE task='核对并汇总并行任务'").fetchone()[0]
        ledger = branch_usage(self.room.net, eid)
        self.assertFalse(ledger['missing'])
        self.assertEqual({g['role']: len(g['rows']) for g in ledger['groups']}, {'plan':1, 'branch':count * (2 if write else 1), 'summary':1})

    def test_unguarded_report_still_omits_writes(self):
        report = layers.Layered('固定提示', user='核对结果', forked=True)
        with patch.object(chatgpt_signin, 'respond_with_tools', return_value='只读') as wire:
            GPTConnector('fixture').send(report, read=self.project)
        tools = wire.call_args.args[4]
        self.assertIn('read_file', str(tools))
        for name in ('write_file', 'replace_in_file', 'run_command'):
            self.assertNotIn(name, str(tools))

    def test_three_reads_no_wait_with_matching_summary(self):
        self.compare('gpt', 3)

    def test_four_reads_release_on_receipt(self):
        self.compare('gpt')

    def test_four_reads_chat_completions(self):
        self.compare('deepseek')

    def test_four_writers_separate_from_summary(self):
        self.compare('gpt', write=True)


class WorkPolicy(ParallelFixture):
    def test_switch_while_queued_does_not_receive_frozen_work_or_report(self):
        self.plan[1]['文件'] = ['0.txt']
        self.begin()
        self.assertTrue(self.entered[2].wait(5))
        self.room.members['codex'] = self.fake('codex')
        self.free()
        self.assertNotIn(1, self.calls)
        self.assertFalse(self.results)
        self.assertTrue(any('自动汇总未成功' in d.get('text','') for k,d in self.events if k=='reply'))
        self.assertFalse(self.room.file_claims)

    def test_retry_rejects_changed_model(self):
        self.fail_one = True
        self.begin()
        self.free()
        saved, = self.room.net._branch_failures.values()
        self.room.members['codex'].model = 'other'
        self.assertIn('请重新派工', self.room._retry_branch('codex', saved))
        self.assertFalse(self.room.build_request_cards())

    def test_policy(self):
        api = ds.APIMember('deepseek','DeepSeek','https://api.deepseek.com',ds.CHAT_MODEL,None)
        gpt = GPTConnector()
        jobs = [('test','',[f'{i}.txt'],{'readonly':False}) for i in range(10)]
        batch = dict(prompt=layers.Layered('base', user='x'*6000), images=(), shared=0)
        def qualifies(c, n=4, auto=True):
            return build.lead_work(c, jobs[:n], batch, False, auto, 3)
        self.assertEqual([i for i in range(2,11) if qualifies(gpt,i)], [4,7,10])
        self.assertFalse(qualifies(gpt,auto=False))
        self.assertFalse(qualifies(api))
        self.assertFalse(qualifies(CLIConnector('codex')))
        api.pinned = True
        self.assertTrue(qualifies(api))
        jobs[0][-1]['readonly'] = True
        self.assertFalse(qualifies(gpt))
        jobs[0][-1]['readonly'] = False
        jobs[0][2][0] = '1.TXT'
        self.assertFalse(qualifies(gpt))
        batch.update(presentation='显示提示', report_prefix=True, updated_sample=True)
        self.assertFalse(build.report_prompt(batch).report_rules)
        self.assertIn(build.SELF_SPLIT, build.DELEGATE_HOW)
        self.assertIn(prompt_locale.SELF_SPLIT, prompt_locale.DELEGATE_HOW)
