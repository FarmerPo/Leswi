"""Codex room additions use real geometry and the production placement gate."""
import unittest

from tests import test_furniture_contract as contract


class CodexRoomTests(unittest.TestCase):
    def test_decor_geometry_movable_pieces_and_full_width_route(self):
        page = contract.STYLE_PAGE.replace('<pre id="result">',
            '<script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script><pre id="result">')
        page = page.replace('runFurnitureStyleTests', 'runCodexRoomTests').replace(
            './furniture_styles.test.js', './furniture_codex.test.js')
        report = contract.FurnitureContractTests()._run_page(page)
        self.assertEqual(report['additions'], 7)
        print(f"三号房新增家具：{report['checks']} 条断言通过；通路 {report['pathPoints']} 点；未统一接入")
