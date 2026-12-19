import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from memorynet.markdown_view import parse


def plain(text):
    return ''.join(p for p, _ in parse(text))


def tagged(text, tag):
    return [p for p, tags in parse(text) if tag in tags]


class MarkdownTests(unittest.TestCase):
    def test_symbols_from_a_real_reply_are_turned_into_formatting(self):
        # From the user's screenshot (GPT's answer about the name).
        reply = ('我觉得这组解释比硬凑谐音更完整，而且 **五个单词的首字母正好是 L·E·S·W·I**。\n\n'
                 '- **Linked Experiences | 连接经历**：让零散的对话产生联系。\n'
                 '> **忆伴，让每次对话都有来处。**\n'
                 '1. **Identity 单独一个词**，可以写成 *Lasting Identity* 之类。')
        shown = plain(reply)
        for symbol in ('**', '> ', '- ', '*Lasting'):
            self.assertNotIn(symbol, shown)
        self.assertIn('五个单词的首字母正好是 L·E·S·W·I', tagged(reply, 'md_bold'))
        self.assertIn('Lasting Identity', tagged(reply, 'md_italic'))
        self.assertTrue(any('忆伴' in p for p in tagged(reply, 'md_quote')))
        self.assertIn('• ', shown)
        self.assertIn('1. ', shown)

    def test_code_is_kept_exactly(self):
        reply = '运行 `python -m memorynet.app`：\n```\nx = a*b*c\n**不是加粗**\n```\n完'
        self.assertIn('python -m memorynet.app', tagged(reply, 'md_code'))
        block = ''.join(tagged(reply, 'md_codeblock'))
        self.assertEqual(block, 'x = a*b*c\n**不是加粗**\n')
        self.assertNotIn('```', plain(reply))

    def test_ordinary_text_is_left_alone(self):
        for text in ('2*3*4 = 24', '文件名 my_file_name.py', '星号 * 单独出现', '普通的一句话。'):
            with self.subTest(text=text):
                self.assertEqual(plain(text), text + '\n')

    def test_headings_links_and_blank_lines(self):
        reply = '## 小结\n\n\n\n看 [文档](https://example.com)'
        self.assertEqual(tagged(reply, 'md_heading'), ['小结'])
        self.assertEqual(plain(reply), '小结\n\n看 文档（https://example.com）\n')


if __name__ == '__main__':
    unittest.main()
