"""Seiza on the real four block bodies, including clothing, tails and table obstacles."""
import unittest

from tests import test_yard_furniture_rehearsal as rehearsal
from tests import test_yard_first_person as first_person
from memorynet.paths import find_edge


class CushionTests(unittest.TestCase):
    def test_four_bodies_sit_hold_rise_and_framework_metadata(self):
        report = rehearsal.FurnitureRehearsalTests()._report('cushion_motion.test.js', 'LESWI_CUSHION_REPORT')
        self.assertTrue(report.get('ok'), report)
        self.assertEqual(len(report['rows']), 8)
        print(f"坐垫正坐：{report['checks']} 条断言，四具身体各按 60/120 帧检查坐下、坐稳、起身")

    def test_real_page_e_sit_and_reselect_exit_on_rising(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行真实页面坐起检查')
        script = r'''
        try {
          for (let i=0; i<1200 && !window.__ready; i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('源码页面没有准备好');
          const {runLiveCushionInputTests} = await import('./cushion_motion.test.js');
          const result = await runLiveCushionInputTests();
          document.body.textContent = 'CUSHION_INPUT_OK ' + JSON.stringify(result);
        } catch(e) {document.body.textContent = 'FAILED ' + e.stack;}
        '''
        first_person.YardFirstPersonTests.run_page(self, edge, script, 'CUSHION_INPUT_OK', yard=False, timeout=120)
