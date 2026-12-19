"""Real desktop dialogs in isolated Edge, with delayed model responses and no live service."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS


class ModelDownloadWindowTests(unittest.TestCase):
    def test_only_current_repair_dialog_receives_updates(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行模型修复窗口检查')
        source = Path(__file__).resolve().parents[1] / 'memorynet/webui'
        with tempfile.TemporaryDirectory(prefix='leswi-model-ui-') as folder:
            root = Path(folder)
            for name in ('style.css', 'i18n.js', 'progress.js', 'files.js', 'brands.js', 'model-download.js', 'phone-link.js'):
                shutil.copyfile(source / name, root / name)
            app, marker, _ = (source / 'app.js').read_text(encoding='utf-8').rpartition('(async function start() {')
            self.assertTrue(marker)
            (root / 'app.js').write_text(app, encoding='utf-8')
            page = (source / 'index.html').read_text(encoding='utf-8').split('<script src="imported-transcript.js">')[0]
            (root / 'index.html').write_text(page + '<script src="check.js"></script></body></html>', encoding='utf-8')
            (root / 'check.js').write_text(CHECK, encoding='utf-8')
            result = subprocess.run([edge, *HEADLESS, '--disable-extensions', '--disable-background-networking',
                                     '--user-data-dir=' + str(root / 'profile'), '--virtual-time-budget=30000',
                                     '--dump-dom', (root / 'index.html').as_uri()],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True)
            self.assertIn('<pre>ok</pre>', result.stdout.decode('utf-8', 'replace')[-1000:])


CHECK = r"""
const rooms = [{id:'a', name:'工作区甲'}, {id:'b', name:'工作区乙'}];
const state = space => ({space, spaces:rooms, members:[], avatar_members:[], modes:[], projects:[], lanes:[]});
const working = percent => ({phase:'working', percent, done:percent, total:100});
const failed = {phase:'failed', reason:'network'}, done = {...working(100), phase:'done', present:true};
let model = working(10), hold, action, reads = 0;
api = async (path, body) => {
  if (path === '/api/do/embed_model') {
    reads++;
    action = body.do;
    if (hold) { const reply = hold; hold = null; return reply; }
    return model;
  }
  if (path === '/api/do/phone') return {space:S.space.name, project:'演示', addresses:['192.0.2.1']};
  if (path === '/api/do/plugin_inbox') return {cards:[], installed:[]};
  if (path.startsWith('/api/settings')) return {version:'dev', builtin:[], added:[], presets:[], connections:[], power:[],
    attention:{}, plugins:[], skills:[], names:[], standing:[], drawers:[], watch:{state:{}}, gallery:{}};
  return {};
};

async function checkDialogs() {
  const check = (ok, why) => { if (!ok) throw Error(why); };
  const tick = (ms = 10) => new Promise(resolve => setTimeout(resolve, ms));
  const click = async id => { $(id).click(); await tick(); };
  const close = () => $('dialog').querySelector('[data-close]').click();
  const beside = () => $('modal').dispatchEvent(new MouseEvent('mousedown', {bubbles:true}));
  const delay = () => {
    let release;
    hold = new Promise(resolve => { release = resolve; });
    return release;
  };
  const repair = 'embedModelBtn';
  wire();
  await showSpace(state(rooms[0]));
  for (const path of ['backdrop', 'button', 'replace', 'switch']) {
    for (const next of [working(25), failed, done]) {
      model = working(10);
      if ($(repair).hidden) { recheckEmbedModel(); await tick(); }
      await click(repair);
      check($('embedStop') && !$('modal').hidden, path + ' did not open');
      // Reproduce the original next poll after closing, and also a poll already in flight.
      const before = reads;
      const release = path === 'backdrop' ? null : delay();
      if (release) await tick(1250);
      if (path === 'backdrop') beside();
      if (path === 'button') close();
      if (path === 'switch') await showSpace(state(rooms.find(s => s !== S.space)));
      if (path !== 'replace') check($('modal').hidden, path + ' did not close');
      const phone = path === 'backdrop' || path === 'replace';
      await click(phone ? 'openPhone' : 'openSettings');
      const field = $(phone ? 'phoneAddress' : 'standingText');
      check(field, path + ' missing destination');
      if (!phone) field.value = '保留输入';
      model = next;
      if (release) { release(next); await tick(); } else await tick(1250);
      check(reads > before && !hold && action === 'status', 'no background poll');
      check(field.isConnected && !$('modal').hidden && (phone || field.value === '保留输入'),
            path + ' overwritten by ' + next.phase);
      check($(repair).hidden === !!next.present, 'wrong toolbar state');
      if (phone) await click('phoneDone'); else { close(); await tick(); }
      check($('modal').hidden, 'destination cannot close');
      if (!next.present) {
        await click(repair);
        check(next === failed ? $('embedStart')?.textContent === '重试' : $('dialog').textContent.includes('25%'),
              'stale on reopen');
        close();
      }
    }
  }

  // Delay the first status read, then replace the dialog before the reply arrives.
  model = working(40);
  recheckEmbedModel(); await tick();
  const opened = delay();
  await click(repair);
  check(!hold && action === 'status', 'missing status on open');
  beside();
  await click('openPhone');
  opened(failed); await tick();
  check($('phoneStart'), 'late open replaced pairing');
  await click('phoneDone');
  await click(repair);
  const cancelled = delay();
  await click('embedStop');
  check(!hold && action === 'cancel', 'missing cancel');
  close();
  model = working(70);
  await click(repair);
  cancelled(failed); await tick();
  check($('dialog').textContent.includes('70%'), 'old cancellation repainted a new repair');
  model = done; await tick(1250);
  check($('dialog').textContent.includes('下载好了') && $(repair).hidden, 'live completion missing');
  close();
}
const errors = [];
addEventListener('error', e => errors.push(e.message));
addEventListener('unhandledrejection', e => errors.push(e.reason.stack));
addEventListener('load', async () => {
  try { await checkDialogs(); } catch (e) { errors.push(e.stack); }
  const result = document.createElement('pre');
  result.textContent = errors.join('\n') || 'ok';
  document.body.replaceChildren(result);
});
"""
