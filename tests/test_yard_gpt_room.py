"""GPT room uses owner geometry and the production full-width placement gate."""
import unittest

from tests import test_furniture_contract as contract
from tests import test_yard_furniture_rehearsal as rehearsal


class GptRoomTests(unittest.TestCase):
    def test_phase_two_cushions_with_each_real_body(self):
        report = rehearsal.FurnitureRehearsalTests()._report(
            'furniture_gpt_cushion.test.js', 'LESWI_GPT_CUSHION_REPORT')
        self.assertTrue(report.get('ok'), report)
        self.assertEqual(report['scope'], 'real-room-current-body-seat-check')
        self.assertEqual(len(report['rows']), 8)
        self.assertEqual(len({row['body'] for row in report['rows']}), 4)
        self.assertFalse(report['integrated'])
        for row in report['rows']:
            self.assertTrue(row['ok'], row)
            self.assertGreaterEqual(row['gap'], 0.30 - 1e-9)
            self.assertLessEqual(row['gap'], 0.50 + 1e-9)
            self.assertGreater(row['facingDot'], 0.999)
        print(f"二号房坐垫：{report['checks']} 条断言；真实房间两个坐垫 × 四具身体坐下/保持/起身通过")

    def test_owner_door_decor_and_phase_two_route(self):
        page = contract.STYLE_PAGE.replace('<pre id="result">',
            '<script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script><pre id="result">')
        page = page.replace('runFurnitureStyleTests', 'runGptRoomTests').replace(
            './furniture_styles.test.js', './furniture_gpt.test.js')
        report = contract.FurnitureContractTests()._run_page(page)
        self.assertEqual(report['additions'], 12)
        print(f"二号房：{report['checks']} 条断言通过；新增12件；通路 {report['pathPoints']} 点；未统一接入")
