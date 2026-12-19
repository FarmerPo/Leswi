"""在桌前干活的页面一侧（yard_desk.test.js）放在真页面里跑：工作群叫她时先松开牵着的手、一下坐到座位上、被碰只有本能反应、
干完仍坐着、起身后座位空出来。后端是页面里的假接口，不碰 Leswi。"""
import re
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class YardDeskPageTests(unittest.TestCase):
    def test_desk_and_companion_chair_move_as_one_group(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行配套家具检查')
        script = r'''
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page not ready');
          const { runDeskGroupInputChecks } = await import('./yard_prop_groups.test.js');
          const checks = await runDeskGroupInputChecks();
          document.body.textContent = `YARD_DESK_GROUP_OK ${checks}`;
        } catch(e) { document.body.textContent = 'FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_DESK_GROUP_OK',
                                                      layout={'items': []}, timeout=180, phase_two=True)
        print(re.search(r'YARD_DESK_GROUP_OK[^<]*', out).group(0))

    def test_called_to_work_she_is_at_her_seat_on_the_real_page(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子检查')
        script = r'''
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const { runYardDeskChecks } = await import('./yard_desk.test.js');
          const checks = await runYardDeskChecks();
          if (errors.length) throw Error('页面报错：'+errors.join(';'));
          document.body.textContent = `YARD_DESK_OK ${checks.length}`;
        } catch(e) { document.body.textContent = 'FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_DESK_OK', layout={'items': []}, timeout=240)
        print(re.search(r'YARD_DESK_OK[^<]*', out).group(0))

    def test_phase_two_rooms_desk_seat_and_screen(self):
        """第二阶段四间房（只在测试自己的副本里打开总开关，项目里的开关不动）：四人各坐自己桌子规格的座位、椅子一并占住、
        屏幕亮；一人干完只灭她的屏幕；起身走开后座位和椅子都空出来。"""
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子检查')
        script = r'''
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const { runYardDeskPhase2Checks } = await import('./yard_desk.test.js');
          const checks = await runYardDeskPhase2Checks();
          if (errors.length) throw Error('页面报错：'+errors.join(';'));
          document.body.textContent = `YARD_DESK_P2_OK ${checks.length}`;
        } catch(e) { document.body.textContent = 'FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_DESK_P2_OK', layout={'items': []},
                                                      timeout=300, phase_two=True)
        self.assertIn(yard_page.PHASE_TWO_OFF, (yard_page.YARD / 'furniture_styles.js').read_text(encoding='utf-8'))
        print(re.search(r'YARD_DESK_P2_OK[^<]*', out).group(0))


if __name__ == '__main__':
    unittest.main()
