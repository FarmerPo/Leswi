"""General tasks only. Temporary projects, real tools and a local controlled transport."""
import json
import threading
import unittest
from unittest.mock import patch
from memorynet import build, connector_codex, deliveries, memory_tools
from tests.test_icon_branches import svg
from tests.test_build import Base
from memorynet.connector_gpt import GPTConnector
from memorynet import connector_deepseek as ds
from memorynet.member_tasks import branch_usage


class WorkDelivery(Base):
    def run_batch(self, who):
        import time
        self.stub_checkpoints()
        c = GPTConnector('fixture') if who == 'gpt' else ds.APIMember(who, 'DeepSeek', 'https://api.deepseek.com', ds.CHAT_MODEL, None, vision=True)
        room = self.make({who:c})
        self.enterContext(patch.object(room,'mcp_servers_for',return_value={}))
        room.set_mode('free')
        room.set_all_power(False)
        plan = [{'编号':str(n), '成员':who, '只读':True, '做什么':f'制作分区{n}'} for n in range(5)]
        uid = room.net.record('user', '凭据杉木', lane='旧话')
        (self.project/'palette.txt').write_text('翠色冬青', encoding='utf8')
        reports, work, changes = [], {}, []
        open_gate = threading.Event()
        entered = [threading.Event() for _ in range(3)]
        def render(i):
            return svg(i).replace('#ff0000', '#ffaa00' if i>=12 else '#ff0000')
        def fake(_,prompt,cancelled,**kw):
            session = kw['tool_session']
            kw['usage']({'input_tokens': 300, 'cached_input_tokens': 100, 'output_tokens': 7}, 'fixture')
            entry = room._task_entry(who)
            job = entry.get('progress_job')
            if job:
                idx = job['branch_index']
                names = {t['name'] for t in session.tools}
                self.assertTrue({'write_delivery_file','memory_originals'} <= names)
                # Offered like the planner's (cached prefix), refused when a worker calls them.
                self.assertTrue({'note_self','handoff','manage_work'} <= names)
                self.assertIn('并行任务不能调用', session.run('handoff', {}))
                self.assertNotIn('凭据杉木', str(prompt))
                self.assertNotIn('翠色冬青', str(prompt))
                self.assertNotIn('统一图标设计', str(prompt))
                self.assertIn('共同标准：圆心24',str(prompt))
                self.assertIn('[并行任务]',str(prompt))
                if idx < 3:
                    entered[idx].set()
                    self.assertTrue(open_gate.wait(12))
                self.assertEqual('改用橙色' in str(prompt),idx>=3)
                self.assertIn('凭据杉木',str(session.run('memory_originals',{'ids':[uid]})))
                from memorynet.gpt_tools import ProjectTools
                session.bind(ProjectTools(self.project).run)
                self.assertIn('翠色冬青',str(session.run('read_file',json.dumps({'path':'palette.txt'}))))
                for i in range(idx*4,idx*4+4):
                    data = '<svg><script/></svg>' if i==3 else render(i)
                    session.run('write_delivery_file',{'name':f'i{i}.svg','content':data})
                work[idx] = True
                return '本项制作完毕。'
            if entry.get('branch_summary'):
                reports.append(str(prompt))
                self.assertIn('未通过检查',str(prompt))
                self.assertNotIn('<script/>',str(prompt))
                self.assertIn('i3.svg',str(prompt))
                self.assertIn('circle19',str(prompt))
                self.assertIn('改用橙色',str(prompt))
                session.run('write_delivery_file',{'name':'i3.svg','content':render(3)})
                return '修正第三号，统一交付。'
            if '聊一句' in str(prompt):
                ids = [room._work_id(j) for j in room.assignment_jobs if not j.get('admitted')]
                changes.append(session.run('manage_work',{'action':'edit','ids':ids,'spec':'改用橙色'}))
                return '仍能聊天。'
            return '共同标准：圆心24。<分工>'+json.dumps(plan,ensure_ascii=False)+'</分工>'
        self.enterContext(patch.object(type(c),'send',fake))
        self.enterContext(patch('subprocess.Popen',side_effect=AssertionError('no CLI')))
        try:
            room.send('五批制作',targets=[who],lane='测试')
            self.assertTrue(all(e.wait(6) for e in entered))
            result = room.send('聊一句，调整后两项。',targets=[who],lane='测试')
            self.assertIn('仍能聊天',result[who]['text'])
            self.assertFalse(work)
            self.assertIn('已处理 2 项',str(changes))
        finally:
            open_gate.set()
            end = time.monotonic()+15
            while (room.assignment_jobs or room.space_holds) and time.monotonic()<end:
                time.sleep(.03)
        self.assertEqual(len(work),5,str(reports)[-1250:])
        self.assertEqual(len(reports),1)
        row, = room.net.db.execute("select id,reply_id from executions where task='核对并汇总并行任务'").fetchall()
        rid=row['reply_id']
        files=dict(room.read_file(rid,f['index']) for f in room.files_for(rid))
        self.assertEqual(files,{f'i{i}.svg':render(i).encode() for i in range(20)})
        self.assertEqual({g['role']:len(g['rows']) for g in branch_usage(room.net,row['id'])['groups']},{'plan':1,'branch':5,'summary':1})

    def test_shared_brief_and_tools(self):
        self.run_batch('gpt')

    def test_chat_completions(self):
        self.run_batch('deepseek')


class Integrity(unittest.TestCase):
    def test_conflicting_repair_does_not_erase_good_file(self):
        original = [('x.svg',svg(0).encode())]
        for replacement in [('x.svg',b'<svg><script/></svg>'), ('X.svg',svg(1).encode())]:
            batch = dict(files=original)
            result = dict(delivery_files=[replacement])
            deliveries.merge_work(batch,result,False)
            self.assertEqual(result['delivery_files'],original)
            self.assertTrue(batch['warnings'])

    def test_bounded_review(self):
        files = [('private.txt',b'token-do-not-forward'),('x.svg',b'x'*6001)]
        self.assertNotIn('token-do-not-forward',deliveries.review_work(dict(files=files)))
        self.assertNotIn('xxx',deliveries.review_work(dict(files=files)))

    def test_old_binding_rejected(self):
        with self.assertRaises(ValueError):
            build.take_assignments('<分工>[{"成员":"codex","做什么":"测试","只读":true,"图标":{}}]</分工>')

    def test_codex_worker_reads_what_she_reads(self):
        # A worker is the member herself: her global instructions do not stop her (user 2026-12-15).
        self.assertFalse(hasattr(connector_codex, 'check_work_home'))
