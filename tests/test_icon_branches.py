import unittest
from memorynet import deliveries


def svg(i):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" id="circle{i}">'
            f'<circle cx="24" cy="24" r="{i+2}" stroke="#0000ff" stroke-width="2" fill="#ff0000"/></svg>')


class SvgChecks(unittest.TestCase):
    def test_any_drawing_passes_unchanged(self):
        rich = ('<svg xmlns="http://www.w3.org/2000/svg" width="320" height="120" viewBox="0 0 320 120">'
                '<defs><linearGradient id="g"><stop offset="0" stop-color="red"/></linearGradient></defs>'
                '<g transform="translate(4 4)"><rect width="300" height="100" fill="url(#g)"/>'
                '<text x="10" y="60">Leswi</text></g></svg>')
        for raw in (svg(0), rich):
            self.assertEqual(deliveries.checked_work([('a.svg', raw.encode())]), ([('a.svg', raw.encode())], []))

    def test_broken_or_active_svg_is_refused(self):
        for raw in ('bad', svg(0)*2, '<!DOCTYPE svg>'+svg(0), '<html/>', svg(0).replace('<circle', '<script/><circle'),
                    svg(0).replace('circle ', 'circle onload="x" '), svg(0).replace('<circle', '<foreignObject/><circle')):
            self.assertEqual(deliveries.checked_work([('a.svg', raw.encode())]), ([], ['a.svg']), raw)
