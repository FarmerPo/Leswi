"""六人院子慢帧测量，只在临时页面插入计时，不修改运行代码。

运行 python -B -m tests.test_yard_frame_spikes，随后用有画面的浏览器打开打印的网址。
测量结束后报告打印到终端；布局、缓存、页面副本随服务器退出删除。
这是诊断脚本，不把某台机器的帧率作为发布测试的通过条件。
"""
import http.server
import json
import pathlib
import shutil
import tempfile
import threading
import urllib.parse
import unittest

from tests.test_yard_first_person import YARD
from tests.yard_server import handler


PROBE = r'''
const probe = window.__frameProbe = {
  stage: '首次进入与后台准备', frames: [], spans: [], errors: [], active: new Set(),
  sync(name, fn) {
    const start = performance.now();
    try { return fn(); }
    finally { this.spans.push({name, start, end: performance.now(), stage: this.stage, async: false}); }
  },
  wrap(object, key, name) {
    const original = object[key], p = this;
    object[key] = function(...args) {
      const start = performance.now(), stage = p.stage;
      const value = p.sync(name + '同步入口', () => original.apply(this, args));
      if (!value?.then) return value;
      p.active.add(name);
      return value.finally(() => {
        p.spans.push({name, start, end: performance.now(), stage, async: true}); p.active.delete(name);
      });
    };
  }
};
addEventListener('error', e => probe.errors.push(e.message));
addEventListener('unhandledrejection', e => probe.errors.push(String(e.reason)));
addEventListener('visibilitychange', () => probe.errors.push('测量期间页面可见性变化：' + document.visibilityState));
'''

SCENARIO = r'''
import * as THREE from 'three';
const p = __frameProbe, sleep = ms => new Promise(r => setTimeout(r, ms));
const until = async (fn, label) => {
  const end = performance.now() + 120000;
  while (!fn()) { if (performance.now() > end || p.errors.length) throw Error(label + '未完成：' + p.errors.join(';')); await sleep(50); }
};
const operations = [], travel = [], visibility = document.visibilityState;
let moving = false, moveRequest;
try {
  await until(() => window.__ready, '页面加载');
  if (__people.length !== 6) throw Error('必须有六个成员模型');
  if (visibility !== 'visible') throw Error('需要前台可见页面');
  const W = __world, P = W.props, H = __YARD.house, m = __YARD.metersPerUnit, nav = __yardNav;
  for (const [o, key, label] of [[W,'relight','光照更新'], [W,'prepareTimes','其余时辰准备'],
    [W,'rebuildNav','路线图更新'], [__yardSense,'setFurniture','感知索引更新'], [P,'setFixture','保存门窗状态']]) p.wrap(o, key, label);
  await P.ready;
  // Keep the ordinary automatic preparation running; include it in a separate stage.
  await W.prepareTimes(); await until(() => !__yardTime.busy && !P.busy, '初始光照');
  const near = (x,z) => { const n = nav.nearest(new THREE.Vector3(x,H.floor,z),false); if (!n) throw Error('没有可走位置'); return n.pos.clone(); };
  const hallZ = (H.gallery.z0 + H.gallery.z1) / 2;
  __people.forEach((a,i) => { a.manual = {pos: near(H.doors[i%4] + (i>=4 ? 20 : -15),hallZ), yaw:0, walking:false}; });
  __avatar.manual = {pos: near(H.west.x0 + 20,H.west.z1 - 30),yaw:0,walking:false};
  p.stage = '六人在走廊待机'; await sleep(3000);
  const change = async (row, open) => {
    p.stage = (row.kind === 'door' ? '门' : '窗帘') + ' ' + row.id + (open ? '打开' : '关闭');
    const start = performance.now(), ok = await P.setFixture(row.id,{open});
    operations.push({stage:p.stage,ok,ms:performance.now()-start});
    if (!ok) throw Error('操作被拒绝：' + p.stage);
    await until(() => !__yardTime.busy && !P.busy, p.stage);
    await nav.ready; await sleep(1000);
  };
  const fixtures = P.snapshot().fixtures;
  const doors = fixtures.filter(f => f.kind === 'door' && f.id.includes('front')).slice(0,2);
  const curtains = fixtures.filter(f => f.kind === 'curtain').slice(0,2);
  if (doors.length !== 2 || curtains.length !== 2) throw Error('门或窗帘数量不足');
  for (const row of [...doors,...curtains]) { await change(row,false); await change(row,true); }
  const targets = __people.map(a => a.manual.pos.clone()), previous = targets.map(v=>v.clone());
  const step = () => {
    if (!moving) return;
    p.sync('记录六人实际走路距离', () => __people.forEach((a,i) => {
      travel[i] += previous[i].distanceTo(a.wrap.position)*m; previous[i].copy(a.wrap.position);
    }));
    moveRequest = requestAnimationFrame(step);
  };
  travel.push(...__people.map(() => 0)); moving = true; step();
  for (let round=0;round<4;round++) {
    p.stage = '走廊与房间往返 ' + (round+1);
    __people.forEach((a,i) => {
      const room = i%4, z = round%2 ? hallZ : H.z1-H.doorIn-30;
      targets[i].copy(near(H.doors[room] + (i>=4 ? 12 : -8),z));
      a.manual=null;a.stay=true;
      a.nav = {kind:'cmd',job:{kind:'go',p:a,member:a.member,id:`measure-${round}-${i}`},phase:'walk',pos:a.wrap.position.clone(),yaw:a.wrap.rotation.y,stand:targets[i],t0:a.lastT};
    });
    const x = H.doors[round], eyeZ = round%2 ? hallZ : H.z1-45;
    __cam.position.set(x,H.floor+46,eyeZ); __controls.target.set(x,H.floor+26,eyeZ-40); __controls.update();
    await sleep(6000);
    operations.push({stage:p.stage,remainingMeters:__people.map((a,i)=>a.wrap.position.distanceTo(targets[i])*m)});
  }
  for (const time of ['noon','night','dusk']) {
    p.stage = '六人走动时换时辰 ' + time;
    const result = await __yardTime.set(time); operations.push({stage:p.stage,...result});
    if (!result.ok) throw Error(result.reason); await sleep(2000);
  }
  moving = false; cancelAnimationFrame(moveRequest);
  __people.forEach(a => {a.nav=null;a.stay=true;});
  p.stage = '结束后待机'; await sleep(3000);
} catch(e) { p.errors.push(e.stack); }
finally {
  moving = false; cancelAnimationFrame(moveRequest);
  const rows = p.frames, sorted = rows.map(f=>f.intervalMs).sort((a,b)=>a-b);
  const stages = [...new Set(rows.map(f=>f.stage))].map(stage => {
    const frames=rows.filter(f=>f.stage===stage), intervals=frames.map(f=>f.intervalMs).sort((a,b)=>a-b);
    return {stage,frames:frames.length,over50:intervals.filter(x=>x>50).length,
      p95Ms:intervals[Math.floor((intervals.length-1)*0.95)],maxMs:intervals.at(-1)};
  });
  const spikes = rows.filter(f=>f.intervalMs>50).map(f => ({...f,
    spans:p.spans.filter(s=>s.start<f.start && s.end>f.previous).map(s=>({
      name:s.name,async:s.async,ms:s.end-s.start,overlapMs:Math.min(s.end,f.start)-Math.max(s.start,f.previous)
    })).sort((a,b)=>b.overlapMs-a.overlapMs).slice(0,12)}));
  const gl=document.querySelector('canvas')?.getContext('webgl2'), ext=gl?.getExtension('WEBGL_debug_renderer_info');
  const report={visibility,errors:p.errors,people:window.__people?.length,travelMeters:travel,operations,stages,
    frames:rows.length,maxMs:sorted.at(-1),spikes,userAgent:navigator.userAgent,
    viewport:[innerWidth,innerHeight,devicePixelRatio],gpu:ext?gl.getParameter(ext.UNMASKED_RENDERER_WEBGL):'未提供',
    note:'intervalMs 是两次正常画面回调间隔；CPU 分段属于前一帧。异步跨度包含等待，不能当成 CPU 耗时。未测 GPU 执行时间。'};
  window.__frameSpikeReport=report;
  await fetch('/frame-report',{method:'POST',body:JSON.stringify(report)});
}
'''


def instrument(page):
    """Fail on source drift rather than silently measuring the wrong section."""
    replacements = [
        ('</head>', '<script>' + PROBE + '</script></head>'),
        ('function frame() {', '''function frame() {
  const p=__frameProbe, start=performance.now(), previous=p.lastStart;
  if (previous !== undefined) p.frames.push({previous,start,intervalMs:start-previous,stage:p.lastStage,
    cpu:p.lastCpu,active:[...p.active],time:window.__yardTime?.current});
  p.lastStart=start; p.lastStage=p.stage;
  p.cpu={}; frameBody();
  p.lastCpu={...p.cpu,totalMs:performance.now()-start};
}
function frameBody() {'''),
        ('  input.step(dt);', "  const inputStart=performance.now(); input.step(dt); if(__frameProbe.cpu) __frameProbe.cpu.inputMs=(__frameProbe.cpu.inputMs||0)+performance.now()-inputStart;"),
        ('  sumMove += t1 - t0;', '  __frameProbe.cpu.motionMs=t1-t0; __frameProbe.cpu.drawMs=t2-t1;\n  sumMove += t1 - t0;'),
        ('const pieces = () => P.items.filter', "const pieces = () => __frameProbe.sync('感知家具扫描', () => P.items.filter"),
        ('  });\n  YARD_SENSE.pieces = pieces;', '  }));\n  YARD_SENSE.pieces = pieces;'),
        ('</body>', '<script type="module">' + SCENARIO + '</script></body>'),
    ]
    for old, new in replacements:
        if page.count(old) != 1:
            raise ValueError('页面计时入口不唯一或不存在：' + old[:70])
        page = page.replace(old, new)
    return page


class YardFrameSpikeTests(unittest.TestCase):
    def test_missing_measurement_anchor_is_rejected(self):
        page = (YARD / 'dyn.html').read_text(encoding='utf-8')
        instrument(page)
        with self.assertRaises(ValueError):
            instrument(page.replace('  input.step(dt);', '  input.step(1/60);'))


def main():
    with tempfile.TemporaryDirectory(prefix='leswi-yard-frame-spikes-') as folder:
        root = pathlib.Path(folder)
        shutil.copytree(YARD, root / 'yard')
        (root / 'yard/frame-spikes.html').write_text(instrument((YARD / 'dyn.html').read_text(encoding='utf-8')), encoding='utf-8')
        base = handler(root, cache=root / 'cache')
        done, reports = threading.Event(), []

        class Handler(base):
            def do_POST(self):
                if self.path != '/frame-report':
                    return super().do_POST()
                report = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                reports.append(report)
                self.reply(200, {})
                done.set()

        roster = [{'member': name, 'name': name, 'body': body} for name, body in [
            ('a', 'Codex_v4p_kf.bbmodel'), ('b', 'GPT_priest_sf.bbmodel'),
            ('c', 'Claude_v5f.bbmodel'), ('d', 'DeepSeek_v3p_rf.bbmodel')]]
        query = urllib.parse.urlencode({'yard':'1','anim':'idle','roster':json.dumps(roster),
                                       'perf':'a,b','bgm':'0','t':'isolated-frame-spikes'})
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        print(f'测量网址：http://127.0.0.1:{server.server_port}/yard/frame-spikes.html?{query}', flush=True)
        try:
            if not done.wait(360):
                raise TimeoutError('测量未在六分钟内完成')
            print('YARD_FRAME_SPIKES ' + json.dumps(reports[0], ensure_ascii=False), flush=True)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            base.release()


if __name__ == '__main__':
    main()
