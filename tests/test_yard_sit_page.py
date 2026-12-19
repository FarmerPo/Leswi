"""成员坐下的页面一侧（yard_sit.test.js）放在真页面里跑：只坐真座位（说了哪儿就坐那儿的，没说就坐附近空着的），附近没有就就地跪坐；
不管是坐下、起身还是从旧存档打开，院子里都不会多出一把椅子。后端是页面里的假接口，不碰 Leswi。"""
import re
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class YardSitPageTests(unittest.TestCase):
    def test_members_sit_on_real_seats_or_kneel_never_a_made_chair(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子检查')
        script = r'''
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const { runYardSitChecks } = await import('./yard_sit.test.js');
          const checks = await runYardSitChecks();
          if (errors.length) throw Error('页面报错：'+errors.join(';'));
          document.body.textContent = `YARD_SIT_OK ${checks.length}`;
        } catch(e) { document.body.textContent = 'FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_SIT_OK', layout={'items': []}, timeout=240)
        print(re.search(r'YARD_SIT_OK[^<]*', out).group(0))

    def test_last_step_checked_seats_past_six_and_lying_restored(self):
        """座位前最后一段查碰撞、找座位不只看最近 6 个、存档时躺着的重开回到原来那张床（11-16 GPT 审出的三处）。单独开一页，不挤上一页的时间。"""
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子检查')
        script = r'''
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const { runYardSitMoreChecks } = await import('./yard_sit_more.test.js');
          const checks = await runYardSitMoreChecks();
          if (errors.length) throw Error('页面报错：'+errors.join(';'));
          document.body.textContent = `YARD_SIT_MORE_OK ${checks.length}`;
        } catch(e) { document.body.textContent = 'FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_SIT_MORE_OK', layout={'items': []}, timeout=240)
        print(re.search(r'YARD_SIT_MORE_OK[^<]*', out).group(0))


if __name__ == '__main__':
    unittest.main()
