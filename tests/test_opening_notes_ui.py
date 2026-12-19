"""A notice said while Leswi opened, before any window listened (web_guide.opening_notes, Codex review 2026-12-06):
the window's real start shows it once in the main chat of the space it is about. Switched away while that chat still
loads, it does not show in the other space; it waits for the first space's next load, as after a failed first read.

Runs the production app.js and its start in a headless Edge window with the service calls stubbed, the way
test_life_hide_ui does.
"""
import functools
import http.server
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS
from tests.test_lane_tabs_ui import SOURCE


def prepare(root):
    for name in ('style.css', 'files.js', 'brands.js', 'space-wizard.js'):
        (root / name).write_bytes((SOURCE / name).read_bytes())
    app, marker, start = (SOURCE / 'app.js').read_text(encoding='utf-8').rpartition('(async function start() {')
    if not marker or not start.rstrip().endswith('})();'):
        raise AssertionError('Window startup marker changed')
    (root / 'app.js').write_text(app, encoding='utf-8')
    start = marker + start.rstrip()[:-len('();')]  # the real start, called by the check instead of on load
    page = (SOURCE / 'index.html').read_text(encoding='utf-8')
    page = page.replace('<script src="progress.js"></script>',
                        '<script>window.ProgressUI = {route: () => false, reset(){}, setState(){}, context(){}, renderLaneWorkers(){}, seen(){}, '
                        'timing: () => \'\', focus(){}, note(){}, fetchProgress(){}, sendInterjection: async () => null};</script>')
    if '<script src="reading.js"></script>' not in page:
        raise AssertionError('index.html no longer loads reading.js')
    script = SCRIPT.replace('START_SOURCE', json.dumps(start).replace('</', '<\\/'))
    page = page.replace('<script src="reading.js"></script>', script, 1)
    (root / 'index.html').write_text(page, encoding='utf-8')


class OpeningNotesTests(unittest.TestCase):
    def test_real_start_shows_the_opening_notice_once_in_its_own_space(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行启动提示检查')
        with tempfile.TemporaryDirectory(prefix='leswi-opening-notes-') as folder:
            root = pathlib.Path(folder)
            prepare(root)
            finished, results = threading.Event(), []

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_POST(self):
                    results.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'ok')
                    finished.set()

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with (root / 'edge.log').open('wb') as log:
                    process = subprocess.Popen([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                                                '--disable-background-networking', '--window-size=1100,900',
                                                '--user-data-dir=' + str(root / 'profile'),
                                                f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                    try:
                        self.assertTrue(finished.wait(60), '启动提示检查未回传结果')
                        self.assertTrue(results[0].get('ok'), results)
                        self.assertGreaterEqual(results[0]['checks'], 9, results)
                    finally:
                        if os.name == 'nt':
                            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        else:
                            process.terminate()
                        process.wait(timeout=15)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


SCRIPT = r'''
<script>
const realFetch = window.fetch.bind(window);
const startWindow = (0, eval)(START_SOURCE);
window.openingCheck = async function () {
  let checks = 0;
  const check = (ok, why) => { checks++; if (!ok) throw new Error(why); };
  const tick = () => new Promise(r => setTimeout(r, 30));
  const work = {id: 'work', name: '别处'}, other = {id: 'other', name: '小站'};
  const said = '没能存下「别处」的文件夹设置，下次打开这个空间会再试。';
  const stateOf = (space, notes = []) => ({space, spaces: [work, other], life: false, lanes: [], held_calls: [],
                                           members: [], projects: [], modes: [], opening_notes: notes});
  const shown = () => [...$('thread').querySelectorAll('.msg.note')].filter(el => el.textContent === said).length;
  let hold = null, failNext = false;
  api = async path => {
    if (path.startsWith('/api/state')) return stateOf(work, [said]);
    if (path.includes('/api/messages')) {
      if (failNext) { failNext = false; throw new Error('读不到聊天'); }
      if (hold && path.includes('space=work')) await hold;
      return [];
    }
    return path.startsWith('/api/do/') ? {} : [];
  };
  wire = monitorQuota = listen = checkUpgrade = loadHomePause = inviteAttention = showFirstScreen = () => {};
  openDraft = async () => {};
  const fresh = () => { S = null; laneSpace = null; openingNotes = null; $('thread').innerHTML = ''; };

  // 1. a plain opening: the notice shows once in the space it is about, and a reload does not bring it back
  fresh(); await startWindow();
  check(S.space.id === 'work', '启动后不在原来的空间');
  check(shown() === 1, '启动时说的提示没显示，或显示了不止一次：' + shown());
  await loadThread();
  check(shown() === 0, '重新读聊天后提示又出现了');

  // 2. switched to another space while the first chat still loads: not there; back in the first space, once
  fresh();
  let release; hold = new Promise(r => { release = r; });
  check(spacePath('/api/messages', 'work').includes('space=work'), '空间路径变了，检查拦不住原空间的读取');
  const opening = startWindow();
  await tick();
  await showSpace(stateOf(other));
  check(S.space.id === 'other', '没切到另一个空间');
  check(shown() === 0, '原空间的提示跑到了另一个空间');
  release(); hold = null; await opening; await tick();
  check(shown() === 0, '原空间的聊天读完后，提示仍显示在另一个空间');
  await showSpace(stateOf(work));
  check(shown() === 1, '切回原空间后提示没显示一次：' + shown());
  await showSpace(stateOf(other)); await showSpace(stateOf(work));
  check(shown() === 0, '再切回来提示又显示了一次');

  // 3. the first read fails: kept, and shown once the space's chat loads
  fresh(); failNext = true;
  await startWindow();
  check(shown() === 0 && $('thread').textContent.includes('连不上 Leswi'), '第一次读聊天失败时没有按原样报错');
  await loadThread();
  check(shown() === 1, '读聊天失败后再读成功，提示没显示：' + shown());
  return {ok: true, checks};
};
window.openingCheck().catch(e => ({ok: false, error: e.stack}))
  .then(async result => { await realFetch('/result', {method: 'POST', body: JSON.stringify(result)}); });
</script>
'''


if __name__ == '__main__':
    unittest.main()
