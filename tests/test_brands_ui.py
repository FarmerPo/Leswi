"""All provider cards use consistent neutral text badges, without brand logos."""
import functools
import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS

SOURCE = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui'
BADGES = {
    'gpt': 'GP', 'codex': 'CO', 'deepseek': 'DS', 'openrouter': 'OR',
    'claude': 'CL', 'gemini': 'GE', 'grok': 'GR', 'kimi': 'KI',
    'qwen': 'QW', 'zhipu': '智谱', 'ollama': 'OL',
}


class BrandMarkTests(unittest.TestCase):
    def test_all_providers_use_neutral_text_without_logo_assets(self):
        source = (SOURCE / 'brands.js').read_text(encoding='utf-8')
        pairs = re.findall(r"(\w+): '([^']+)'", re.search(r'const text = (\{.*?\});', source, re.S)[1])
        self.assertEqual(dict(pairs), BADGES)
        for old in ('const official', 'const logo', 'const providers', '<img', 'data:image', 'brand-logo'):
            self.assertNotIn(old, source)
        css = (SOURCE / 'style.css').read_text(encoding='utf-8')
        self.assertNotIn('.brand-logo', css)
        self.assertIn('.brand-mark.brand-initials', css)

    def test_document_describes_current_text_badges(self):
        doc = (SOURCE / 'BRAND_ASSETS.md').read_text(encoding='utf-8')
        for badge in BADGES.values():
            with self.subTest(badge=badge):
                self.assertIn('| ' + badge + ' |', doc)
        self.assertIn('不使用品牌 Logo', doc)
        self.assertIn('继续保留', doc)
        self.assertNotIn('SHA-256', doc)

    def test_old_approximations_are_not_kept(self):
        source = (SOURCE / 'brands.js').read_text(encoding='utf-8')
        for old in ('const blossom', 'const spark', 'gemGrad', '<ellipse', '<circle'):
            self.assertNotIn(old, source)
        self.assertNotRegex(source, r'fetch\s*\(|https?://')

    def test_marks_render_offline_and_keep_card_layout(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行成员标识界面检查')
        with tempfile.TemporaryDirectory(prefix='leswi-brands-') as folder:
            root = pathlib.Path(folder)
            for name in ('brands.js', 'style.css'):
                shutil.copyfile(SOURCE / name, root / name)
            (root / 'index.html').write_text(PAGE, encoding='utf-8')
            finished, results, requests = threading.Event(), [], []

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_GET(self):
                    requests.append(self.path)
                    super().do_GET()

                def do_POST(self):
                    if self.path != '/result':
                        self.send_error(404)
                        return
                    results.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'ok')
                    finished.set()

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            process = None
            try:
                with (root / 'edge.log').open('wb') as log:
                    process = subprocess.Popen([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                        '--disable-background-networking', '--window-size=900,800',
                        '--user-data-dir=' + str(root / 'profile'),
                        f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                    self.assertTrue(finished.wait(45), '成员标识检查未回传结果')
                    self.assertEqual(len(results), 1, results)
                    self.assertTrue(results[0].get('ok'), results)
                    self.assertGreaterEqual(results[0]['checks'], 100, results)
                    self.assertTrue(set(requests) <= {'/', '/brands.js', '/style.css', '/favicon.ico'}, requests)
                    print('BRANDS_OK:', results[0]['checks'], 'browser assertions')
            finally:
                if process is not None:
                    if os.name == 'nt':
                        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
                    else:
                        process.terminate()
                    process.wait(timeout=15)
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


PAGE = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<link rel="stylesheet" href="style.css"><link rel="icon" href="data:,">
<style>body{padding:24px}#cards{max-width:760px}</style>
<h2>成员服务标识</h2><div class="brand-grid" id="cards"></div>
<script src="brands.js"></script><script>
(async () => {
  let checks = 0;
  const check = (ok, message) => { checks++; if (!ok) throw Error(message); };
  try {
    const ids = ['gpt', 'codex', 'deepseek', 'openrouter', 'claude', 'gemini', 'grok', 'kimi', 'qwen', 'zhipu', 'ollama', 'api'];
    const names = ['GPT', 'Codex', 'DeepSeek', 'OpenRouter', 'Claude', 'Gemini', 'Grok', 'Kimi', 'Qwen', '智谱', 'Ollama', '其他 API 服务'];
    cards.innerHTML = ids.map((id, i) => `<button class="brand-card" data-id="${id}">${Brands.mark(id)}<span class="brand-text"><b>${names[i]}</b><small>连接服务</small></span></button>`).join('');
    check(!cards.querySelector('img'), 'no provider images or image requests');
    const expected = ['GP', 'CO', 'DS', 'OR', 'CL', 'GE', 'GR', 'KI', 'QW', '智谱', 'OL'];
    let badgeBackground;
    for (const [i, id] of ids.slice(0, 11).entries()) {
      const card = cards.querySelector(`[data-id="${id}"]`);
      check(!card.querySelector('svg, img'), 'no provider logo: ' + id);
      const badge = card.querySelector('.brand-initials');
      check(badge.textContent === expected[i], 'correct text badge: ' + id);
      check(badge.getAttribute('aria-hidden') === 'true', 'no duplicate accessible name');
      check(badge.hasAttribute('data-i18n-skip'), 'badge not translated');
      const background = getComputedStyle(badge).backgroundColor;
      if (i === 0) badgeBackground = background;
      check(background === badgeBackground && background !== 'rgb(255, 255, 255)' && background !== 'rgba(0, 0, 0, 0)', 'uniform dark badge: ' + id);
    }
    for (const width of [760, 320]) {
      cards.style.width = width + 'px';
      for (const card of cards.children) {
        const mark = card.querySelector('.brand-mark'), box = mark.getBoundingClientRect();
        check(box.width === 30 && box.height === 30, 'stable icon size: ' + card.dataset.id);
        check(card.scrollWidth <= card.clientWidth, 'no clipped card: ' + card.dataset.id);
        check(card.querySelector('b').innerText.length > 0, 'full member name retained');
      }
    }
    for (const id of ids.slice(4, 11)) {
      const card = cards.querySelector(`[data-id="${id}"]`);
      check(!card.querySelector('svg, img'), 'no unconfirmed logo: ' + id);
      check(card.querySelector('.brand-initials').innerText.length > 0, 'neutral text: ' + id);
    }
    for (const [alias, id] of [['openai', 'gpt'], ['anthropic', 'claude'], ['custom', 'api']])
      check(Brands.mark(alias) === Brands.mark(id), 'alias: ' + alias);
    for (const id of ['missing', '__proto__', 'constructor', 'toString', '<img src=x onerror=alert(1)>', null])
      check(Brands.mark(id) === Brands.mark('api'), 'safe unknown member fallback');
    check(Brands.mark('add').includes('stroke-dasharray'), 'connect control retained');
    check(!Brands.mark('add').includes('data-brand'), 'connect is not a provider');
    cards.style.width = '';
    await fetch('/result', {method:'POST', body:JSON.stringify({ok:true, checks})});
  } catch (e) {
    await fetch('/result', {method:'POST', body:JSON.stringify({ok:false, checks, error:String(e)})});
  }
})();
</script></html>'''
