"""The round's project folder as a local web address (2026-11-06: the page itself is the browser plugin's)."""
import json
import pathlib
import socket
import tempfile
import unittest
import urllib.error
import urllib.request

from memorynet import preview
from memorynet.gpt_tools import ProjectTools, project_tools


class PreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='leswi-79-test-')
        self.addCleanup(temp.cleanup)
        self.addCleanup(preview.stop)
        self.root = pathlib.Path(temp.name)
        self.project = self.root / '网页项目'
        self.project.mkdir()
        (self.project / 'index.html').write_text('<title>预览测试</title>', encoding='utf-8')

    def test_the_folder_is_served_and_the_member_is_told_where(self):
        text = preview.instruction(self.project)
        url = preview.session(self.project).url
        self.assertIn(url, text)
        self.assertIn('浏览器插件', text)
        (self.project / 'game.js').write_text('export const x = 1', encoding='utf-8')
        with urllib.request.urlopen(url + 'game.js') as response:
            self.assertEqual(response.headers['Content-Type'], 'text/javascript')
        with urllib.request.urlopen(url) as response:
            self.assertIn('预览测试', response.read().decode('utf-8'))
        with urllib.request.urlopen(preview.session(self.project).origin + '/favicon.ico') as response:
            self.assertEqual(response.status, 204)  # not a 403 the member reads as a page error

    def test_port_conflict_reuse_project_switch_and_shutdown(self):
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', 0))
            occupied.listen()
            port = occupied.getsockname()[1]
            session = preview.session(self.project, port=port)
            self.assertNotEqual(session.server.server_port, port)
            self.assertIs(preview.session(self.project), session)
            other = self.root / 'other'
            other.mkdir()
            (other / 'index.html').write_text('另一项目', encoding='utf-8')
            second = preview.session(other)
            with urllib.request.urlopen(second.url) as response:
                self.assertEqual(response.read().decode('utf-8'), '另一项目')
            preview.stop(self.project)
            self.assertFalse(preview.active(self.project))
            self.assertTrue(preview.active(other))
            with self.assertRaises(OSError):
                urllib.request.urlopen(session.url, timeout=3)

    def test_http_boundary_no_directory_listing_or_link_escape(self):
        session = preview.session(self.project)
        (self.root / 'private.txt').write_text('outside', encoding='utf-8')
        (self.project / 'empty').mkdir()
        (self.project / 'hard.txt').hardlink_to(self.root / 'private.txt')
        for path in ('../private.txt', '%2e%2e/private.txt', 'hard.txt', 'empty/', '.git/config'):
            with self.subTest(path=path), self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(session.url + path)
            self.assertIn(error.exception.code, (403, 404))
            error.exception.close()
        for request in (urllib.request.Request(session.origin + '/'),
                        urllib.request.Request(session.url, headers={'Host': 'untrusted.invalid'}),
                        urllib.request.Request(session.url, headers={'Origin': 'https://other.invalid'})):
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request)
            error.exception.close()

    def test_no_preview_tool_of_leswis_own_is_offered_any_more(self):
        preview.session(self.project)
        self.assertNotIn('preview', [t['name'] for t in project_tools(self.project)])
        self.assertIn('没有这个工具', ProjectTools(self.project, commands=True).run('preview', '{"action":"open"}'))


if __name__ == '__main__':
    unittest.main()
