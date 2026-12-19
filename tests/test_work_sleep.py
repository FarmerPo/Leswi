"""Windows sleep policy for active desktop work, independent of the browser and tray."""
import ctypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call

from memorynet.desktop_window import WorkSleepGuard, _PowerStatus


ON, OFF = 0x80000001, 0x80000000


def room():
    return SimpleNamespace(busy={}, building=None, draw_queue=[], release_pending=0, space_holds=0)


class WorkSleepTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b = room(), room()
        self.app = SimpleNamespace(keep_awake_ac=True, drawing=set(), rooms=lambda: (self.a, self.b))
        self.power = 1
        self.guard = WorkSleepGuard(Mock())
        self.api = self.guard.kernel = Mock()
        self.api.GetSystemPowerStatus.side_effect = self.status
        self.set_state = self.api.SetThreadExecutionState
        self.set_state.return_value = OFF

    def status(self, dest):
        ctypes.cast(dest, ctypes.POINTER(_PowerStatus)).contents.ACLineStatus = self.power
        return True

    def tick(self):
        self.guard.update(self.app)

    def test_parallel_rooms_and_tray_hold_one_system_request_until_only_cards_remain(self):
        self.app.in_tray = True
        self.a.space_holds = 1  # a later leg waits for the user's review
        self.a.build_requests = {'ask': {}}
        self.a.held_calls = {'pending': {}}
        self.tick()
        self.api.GetSystemPowerStatus.assert_not_called()
        self.a.busy['one'] = {}
        self.tick()
        self.b.busy['two'] = {}
        self.tick()
        self.a.busy.clear()
        self.tick()
        self.set_state.assert_called_once_with(ON)
        self.b.busy.clear()
        self.tick()
        self.guard.close()
        self.assertEqual(self.set_state.call_args_list, [call(ON), call(OFF)])

    def test_battery_unknown_power_settings_and_exit_while_working(self):
        self.b.busy['one'] = {}
        for power in (0, 255, 1, 1, 0, 1, 255, 1):
            self.power = power
            self.tick()
            self.assertEqual(self.guard.held, power == 1)
        self.app.keep_awake_ac = False
        self.tick()
        self.app.keep_awake_ac = True
        self.tick()
        self.guard.close()
        self.guard.close()
        self.assertEqual(self.set_state.call_args_list, [call(ON), call(OFF)] * 4)

    def test_running_background_work_not_interrupted_by_member_finishing(self):
        self.a.building = 'builder'
        self.tick()
        self.a.building = None
        self.b.release_pending = 1
        self.tick()
        self.b.release_pending = 0
        self.b.draw_queue.append({'background': True})
        self.tick()
        self.b.draw_queue.clear()
        self.app.embed_download = SimpleNamespace(thread=Mock())
        self.app.embed_download.thread.is_alive.return_value = True
        self.tick()
        self.set_state.assert_called_once_with(ON)
        self.app.embed_download.thread.is_alive.return_value = False
        self.tick()
        self.assertEqual(self.set_state.call_args_list, [call(ON), call(OFF)])

    def test_native_failure_is_retried_and_bad_read_releases(self):
        self.a.busy['one'] = {}
        self.set_state.side_effect = [0, OFF, 0, ON]
        self.tick()
        self.assertFalse(self.guard.held)
        self.tick()
        self.assertTrue(self.guard.held)
        self.api.GetSystemPowerStatus.side_effect = OSError('unavailable')
        self.tick()
        self.assertTrue(self.guard.held)
        self.tick()
        self.assertFalse(self.guard.held)
        self.assertEqual(self.set_state.call_args_list, [call(ON), call(ON), call(OFF), call(OFF)])

    def test_no_native_api(self):
        self.guard.kernel = None
        self.a.busy['member'] = {}
        self.tick()
        self.guard.close()
        self.set_state.assert_not_called()
