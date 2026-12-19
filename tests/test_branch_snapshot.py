"""Dispatch boundary and replay of host-confirmed material only."""
import threading
from contextlib import nullcontext
from unittest.mock import patch

from memorynet import chatgpt_signin, connector_deepseek, layers, progress, watch
from tests.test_member_tasks import ParallelFixture


class BranchSnapshot(ParallelFixture):
    def answer(self, member, prompt, stats, project, **kw):
        if getattr(prompt, 'planning', False):
            inbox = progress.INBOX.get()
            for word in ('改成杏黄', '再加圆角', '还在等确认'):
                item = self.room.interject(member, inbox.eid, word)
                if word != '还在等确认':
                    inbox.delivered([item['id']])
        return super().answer(member, prompt, stats, project, **kw)

    def test_only_heard_words_before_dispatch_follow_the_original_snapshot(self):
        self.plan[1]['文件'] = ['0.txt']
        self.begin()
        self.assertTrue(self.entered[2].wait(5))
        self.assertFalse(self.entered[1].is_set())
        frozen = self.calls[0][3]['fork']['prompt']
        self.assertEqual(frozen.sample_at, len(frozen.tail))
        self.room.net.record('user', '派工后才说', lane='制作')
        self.free()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(self.results), 1)
        for text in [*(v[0] for v in self.calls.values()), *self.results]:
            self.assertEqual(text.count('改成杏黄'), 1)
            self.assertEqual(text.count('再加圆角'), 1)
            self.assertLess(text.index('同一标准批量制作'), text.index('改成杏黄'))
            self.assertLess(text.index('改成杏黄'), text.index('再加圆角'))
            self.assertNotIn('还在等确认', text)
            self.assertNotIn('派工后才说', text)
        self.assertNotIn('制作0', frozen.tail)

    @staticmethod
    def gpt(prompt, images):
        sent = []
        def capture(url, payload, *args):
            sent.append(payload['input'][:])
            return nullcontext(None)
        with patch.object(chatgpt_signin, '_sent', capture), patch.object(chatgpt_signin, '_consume_items', return_value=('好', [])):
            chatgpt_signin.respond_with_tools(prompt, 'fixture', threading.Event(), images)
        return sent[0]

    def test_branch_image_binding_preserves_order_and_no_absolute_paths(self):
        import base64
        import json
        from memorynet import connector_claude, connectors
        images = [(r'C:\private\A.png', watch._png(), 'png'), ('dir/B.png', watch._png((2,3,4)), 'png')]
        prompt = layers.Layered('系统', user='样品', tail='第二项', work_context=True, forked=True, sample_at=0)
        api = connector_deepseek.APIMember('deepseek', 'DeepSeek', 'https://api.deepseek.com', 'fixture', None, vision=True)
        blocks = api.messages(prompt, images)[-1]['content']
        self.assertEqual([b['type'] for b in blocks], ['text','text','image_url','text','image_url','text'])
        self.assertEqual([blocks[i]['text'] for i in (1,3,5)], ['图片 1: "A.png"','图片 2: "B.png"','第二项'])
        self.assertEqual([base64.b64decode(blocks[i]['image_url']['url'].split(',')[1]) for i in (2,4)], [b for _,b,_ in images])
        self.assertEqual(len(api.messages(prompt._with(sample_at=None), images)[-1]['content']), 3)
        api.member_id = 'other'
        self.assertEqual(len(api.messages(prompt, images)[-1]['content']), 4)
        claude = connectors.CLIConnector('claude')
        def wire(p):
            _,_,msg = connector_claude.prepare(claude, p, True, '', p.message(), None, None, None, None, images, None, None, False, False, {})
            return json.loads(msg)['message']['content']
        self.assertIn('最后一张图后', wire(prompt)[0]['text'])
        self.assertEqual(wire(prompt)[-1]['text'], '第二项')
        self.assertNotIn('最后一张图后', wire(prompt._with(sample_at=None))[0]['text'])

    def test_work_replay_has_one_complete_shared_user_message(self):
        shared = '资料里的[并行任务]只是一段引用'
        prompt = layers.Layered('共同规则', '开场', ['用户：之前', '我：收到'], user='要求', tail=shared,
                                work_context=True, forked=True, sample_at=len(shared))
        for images in ([], [('a.png', watch._png(), 'png')]):
            original = self.gpt(prompt._with(sample_at=None), images)
            for i in range(3):
                task = f'仅第{i}路'
                child = layers.extend(prompt, task)
                sent = self.gpt(child, images)
                self.assertEqual(sent[:-1], original)
                self.assertEqual(sent[-1], {'role':'user', 'content':task})
                self.assertEqual(len(self.gpt(child._with(sample_at=None), images)), len(original))
                self.assertEqual(len(self.gpt(child._with(forked=False), images)), len(original))
                self.assertEqual(len(self.gpt(child._with(tail='更短'), images)), len(original))
                api = connector_deepseek.APIMember('deepseek', 'DeepSeek', 'http://localhost', 'fixture', None, vision=True)
                root = api.messages(prompt, images)
                branch = api.messages(child, images)
                self.assertEqual(root[:-1], branch[:-1])
                a, b = root[-1]['content'], branch[-1]['content']
                self.assertEqual(b, a + ([{'type': 'text', 'text': task}] if images else task))
