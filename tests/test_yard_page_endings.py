"""院子页面的三种离开分开回报（WAKE_TERMS 4.3）：刷新是被打断、单纯断开和超时是结果不明；取消要页面停下再确认；
页面不稳时留着的回报，等页面重新应答时只交代一次。走真实的 HTTP 接口，假成员，不碰 Leswi 的数据。"""
import queue
import time
import unittest

from tests import test_home_brake_acceptance as brake


class YardPageEndingTests(unittest.TestCase):
    setUp = brake.EngineBrakeAcceptanceTests.setUp
    close_engines = brake.EngineBrakeAcceptanceTests.close_engines
    request = brake.EngineBrakeAcceptanceTests.request

    def submit(self):
        command = self.home.submit('claude', {'go': '树下'})
        self.assertEqual(self.poll()['commands'][0]['id'], command['id'])
        return command['id']

    def poll(self, page=None):
        status, response = self.request('poll', {'page': page or self.page})
        self.assertEqual(status, 200, response)
        return response

    def status(self, command):
        return self.home.ledger.execute('SELECT status FROM commands WHERE id=?', (command,)).fetchone()[0]

    def wakes(self):
        items = []
        while True:
            try:
                items.append(self.chat.home_queues['claude'].get_nowait())
            except queue.Empty:
                return items

    def test_reloaded_page_names_the_old_one_and_its_work_is_interrupted(self):
        command = self.submit()
        status, session = self.request('session', {'previous': self.page, 'destroyed': True})
        self.assertEqual(status, 200)
        self.assertEqual(self.status(command), 'interrupted')
        self.assertNotEqual(session['page'], self.page)

    def test_new_session_naming_nothing_leaves_the_result_unknown(self):
        command = self.submit()
        self.assertEqual(self.request('session', {})[0], 200)
        self.assertEqual(self.status(command), 'result_unknown')

    def test_reload_claim_only_covers_the_page_it_names(self):
        command = self.submit()
        self.assertEqual(self.request('session', {'previous': 'some-other-page', 'destroyed': True})[0], 200)
        self.assertEqual(self.status(command), 'result_unknown')

    def test_plain_disconnect_is_unknown(self):
        command = self.submit()
        self.assertEqual(self.request('disconnect', {'page': self.page})[0], 200)
        self.assertEqual(self.status(command), 'result_unknown')

    def test_unloading_page_hands_in_its_last_results_before_it_goes(self):
        command = self.submit()
        status, _ = self.request('disconnect', {'page': self.page, 'destroyed': True,
                                                'results': [{'id': command, 'status': 'arrived'}, {'bad': 1}]})
        self.assertEqual(status, 200)
        self.assertEqual(self.status(command), 'arrived')
        self.assertIsNone(self.home.page)

    def test_unloading_page_without_results_is_interrupted(self):
        command = self.submit()
        self.assertEqual(self.request('disconnect', {'page': self.page, 'destroyed': True})[0], 200)
        self.assertEqual(self.status(command), 'interrupted')

    def test_timeout_is_unknown(self):
        command = self.submit()
        self.home.expire_commands(now=time.time() + self.home.command_timeout + 1)
        self.assertEqual(self.status(command), 'result_unknown')

    def test_cancel_is_asked_of_the_page_and_settled_only_when_it_answers(self):
        command = self.submit()
        self.assertTrue(self.home.cancel('claude').get('cancellation_pending'))
        answer = self.poll()
        self.assertEqual(answer['cancel'], [command])
        self.assertEqual(answer['commands'], [])
        self.assertEqual(self.status(command), 'submitted')
        status, response = self.request('cancelled', {'page': self.page, 'id': command})
        self.assertEqual(status, 200, response)
        self.assertEqual(self.status(command), 'interrupted')
        self.assertEqual(self.poll()['cancel'], [])
        self.assertEqual(self.home.suspension('claude')['status'], 'cancelled')
        self.assertEqual(self.request('cancelled', {'page': self.page, 'id': command})[0], 400)

    def test_cancel_answer_from_another_page_is_refused(self):
        command = self.submit()
        self.home.cancel('claude')
        self.assertEqual(self.request('cancelled', {'page': 'not-this-page', 'id': command})[0], 400)
        self.assertEqual(self.status(command), 'submitted')

    def test_held_results_are_told_once_when_the_page_answers_again(self):
        command = self.submit()
        self.wakes()
        self.request('disconnect', {'page': self.page})
        self.assertEqual(self.status(command), 'result_unknown')
        self.assertEqual(self.wakes(), [])
        self.assertTrue([kind for kind, _ in self.events if kind == 'home_brake'])  # the user's window is told
        status, session = self.request('session', {})
        self.assertEqual(status, 200)
        self.assertEqual(self.wakes(), [])  # (connecting is not yet answering)
        self.poll(session['page'])
        told = self.wakes()
        self.assertEqual(len(told), 1)
        self.assertIn('结果不明', told[0]['reason'])
        for _ in range(3):
            self.poll(session['page'])
        self.assertEqual(self.wakes(), [])

    def test_flapping_page_does_not_wake_her_again_and_again(self):
        self.submit()
        self.wakes()
        page = self.page
        for _ in range(4):
            self.request('disconnect', {'page': page})
            page = self.request('session', {'previous': page, 'destroyed': True})[1]['page']
            self.poll(page)
        self.assertLessEqual(len(self.wakes()), 1)


if __name__ == '__main__':
    unittest.main()
