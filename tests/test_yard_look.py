"""Independent real-GPU member-eye captures and scene comparisons, with no home/model integration."""
import base64
import json
import os
import pathlib
import tempfile
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class MemberLookTests(unittest.TestCase):
    def test_real_member_view_images_change_detection_and_timings(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法实测成员视角')
        script = r'''
        try {
          while (!window.__ready) await new Promise(r=>setTimeout(r,50));
          document.querySelector('#measure').click();
          while (!window.__lookReport) {
            const text = document.querySelector('#result').textContent;
            if (text.startsWith('实测失败')) throw Error(text);
            await new Promise(r=>setTimeout(r,50));
          }
          if (!document.querySelector('#result').textContent.includes('检查通过')) throw Error('没有显示中文实测结果');
          document.body.textContent = 'MEMBER_LOOK_OK ' + JSON.stringify(window.__lookReport);
        } catch(e) { document.body.textContent = 'FAILED: ' + e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'MEMBER_LOOK_OK ', timeout=180, page_name='test_member_look.html')
        report = json.loads(out.removeprefix('MEMBER_LOOK_OK '))
        images = report.pop('images')
        with tempfile.TemporaryDirectory(prefix='leswi-look-images-') as folder:
            for entry in images:
                raw = base64.b64decode(entry['data'].split(',', 1)[1], validate=True)
                path = pathlib.Path(folder) / (str(entry['width']) + '.jpg')
                path.write_bytes(raw)
                self.assertEqual(path.stat().st_size, len(raw))
                self.assertTrue(path.read_bytes().startswith(b'\xff\xd8\xff'))
                if os.environ.get('LESWI_LOOK_OUTPUT'):
                    dest = pathlib.Path(os.environ['LESWI_LOOK_OUTPUT'])
                    dest.mkdir(parents=True, exist_ok=True)
                    (dest / path.name).write_bytes(raw)
        self.assertGreaterEqual(report['checks'], 45)
        print('MEMBER_LOOK_MEASURE ' + json.dumps(report, ensure_ascii=False), flush=True)
        if os.environ.get('LESWI_LOOK_OUTPUT'):
            (pathlib.Path(os.environ['LESWI_LOOK_OUTPUT']) / 'measure.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
