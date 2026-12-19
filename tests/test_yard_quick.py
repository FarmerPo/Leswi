"""One real-page smoke check and a per-frame budget; no production instrumentation."""
import json
import os
import pathlib
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard


class YardQuickTests(unittest.TestCase):
    def test_page_walk_furniture_and_frame_budget(self):
        edge = find_edge()
        if not edge:
            self.fail('没有 Edge，快速总体检查不能算通过')
        baseline = json.loads(os.environ.get('LESWI_YARD_FRAME_BASELINE', 'null'))
        script = r'''
        import * as THREE from 'three';
        const errors = [];
        addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          await window.__waitForYardReady();
          window.__pause = true;
          const check = (ok, why) => { if (!ok) throw Error(why); };
          const W = __world, P = W.props, N = __yardNav, body = __avatar, input = __yardInput;
          const frame = anim => __bench(1, anim, undefined, true);
          check(__ready && __people.length === 4 && __people.every(p => p.mesh?.skeleton), '四个真实成员身体加载');
          check(P.items.length > 10 && N.nodes.length > 10, '家具和可走路线加载');
          const saved = P.snapshot();
          check(saved.items.length > 0 && saved.fixtures.some(f => f.kind === 'door'), '家具和门窗可保存');
          check(await P.load(saved), '保存的家具布局能重新读取');
          await N.ready;
          await W.prepareTimes();
          const hud = document.querySelector('#yard-input');
          hud.querySelector('[data-mode]').click(); frame();
          check(input.active && body.manual, '第一人称启用');
          __people.forEach((p,i) => { p.manual = {pos:new THREE.Vector3(220+i*25,0,180),yaw:0,walking:false}; });
          const m = __YARD.metersPerUnit;
          const spots = N.nodes.filter(n => W.standAt(n.pos.x,n.pos.z,0.3/m).ok);
          const start = spots.find(n => N.clear(n.pos,n.pos.clone().add(new THREE.Vector3(0,0,-1/m))));
          check(start, '找到一米长的可走区域');
          body.manual.pos.copy(start.pos); frame();
          input.lookAt(start.pos.clone().add(new THREE.Vector3(0,30,-100))); frame();
          const control = () => {
            const at=performance.now(); let sum=0;
            for(let i=1;i<=3000000;i++) sum+=Math.sqrt(i);
            window.__quickControl=sum;
            return performance.now()-at;
          };
          const p95 = a => [...a].sort((a,b)=>a-b)[Math.ceil(a.length*0.95)-1];
          const controls=[];
          for(let i=0;i<8;i++) { frame(); controls.push(control()); }
          const controlMs=p95(controls.slice(2));
          const previous=FRAME_BASELINE;
          const scale=previous ? controlMs/previous.controlMs : 1;
          check(scale>=0.5 && scale<=2,
            '本机负载变化超过两倍，请空闲后重测：'+JSON.stringify({scale,controlMs}));
          let limit=previous ? previous.p95Ms*8*scale : Infinity;
          const guard=(ms,label,budget=limit) => check(Number.isFinite(ms) && ms<=budget,
            label+' 单帧超出本机基准八倍：'+ms.toFixed(2)+' > '+budget.toFixed(2)+' 毫秒');
          const idle=[];
          for(let i=0;i<48;i++) {
            const at=performance.now(); frame(); const ms=performance.now()-at;
            if(previous) guard(ms,'待机第 '+i+' 帧'); idle.push(ms);
          }
          const reference=previous?.p95Ms ?? p95(idle);
          check(Number.isFinite(reference) && reference>0, '计时基准无效');
          // Eight times p95 tolerates timer quantization, GC and GPU scheduling; every sampled frame is still checked.
          limit=reference*8*scale;
          const samples=[], cold=[];
          const before=body.manual.pos.clone();
          const memberStarts=[];
          for(const p of __people) {
            const at=spots.find(n => n.pos.distanceTo(before)*m>1.5 &&
              memberStarts.every(v=>v.distanceTo(n.pos)*m>0.9) &&
              N.clear(n.pos,n.pos.clone().add(new THREE.Vector3(0,0,-1/m))));
            check(at,'找到成员可走的一米区域');
            p.manual=null; p.stay=false; p.wrap.position.copy(at.pos);
            p.roam={path:[at.pos.clone().add(new THREE.Vector3(0,0,-1/m))],next:0};
            memberStarts.push(at.pos.clone());
          }
          dispatchEvent(new KeyboardEvent('keydown',{code:'KeyW',bubbles:true}));
          for(let i=-8;i<48;i++) {
            // Yield to real animation frames so the shared route budget advances for all four members.
            await new Promise(requestAnimationFrame);
            const at=performance.now(); frame('女走'); const ms=performance.now()-at;
            if(i<0) {
              cold.push(ms);
              if(previous) guard(ms,'启动走动第 '+(i+8)+' 帧',previous.coldMotionMs*8*scale);
            } else { guard(ms,'走动第 '+i+' 帧'); samples.push(ms); }
          }
          dispatchEvent(new KeyboardEvent('keyup',{code:'KeyW',bubbles:true})); frame();
          check(body.manual.pos.distanceTo(before)*m>0.2,'按 W 能在真实院子移动');
          check(__people.every((p,i)=>p.wrap.position.distanceTo(memberStarts[i])*m>0.05),'四个成员都在真实院子移动');
          dispatchEvent(new KeyboardEvent('keydown',{code:'KeyR',bubbles:true}));
          check(input.layer==='menu' && hud.querySelector('[data-menu]').children.length>0,'动作菜单打开');
          dispatchEvent(new KeyboardEvent('keydown',{code:'Escape',bubbles:true}));
          check(input.layer==='none','退出动作菜单');
          const rendered=frame();
          check(rendered.calls>0 && rendered.tris>0,'实际提交院子画面');
          check(!errors.length,'页面没有未捕获异常：'+errors.join(';'));
          document.body.textContent='YARD_QUICK_OK '+JSON.stringify({
            p95Ms:p95([...idle,...samples]), maxMs:Math.max(...idle,...samples), controlMs,
            coldMotionMs:Math.max(...cold), coldFrames:cold.length,
            limitMs:limit, scale, frames:idle.length+samples.length,
            reference:previous?'已保存的本机基准':'本轮待机基准', calls:rendered.calls, triangles:rendered.tris
          });
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''.replace('FRAME_BASELINE', json.dumps(baseline))
        output = yard.YardFirstPersonTests.run_page(self, edge, script, 'YARD_QUICK_OK ', timeout=150)
        result = json.loads(output.removeprefix('YARD_QUICK_OK '))
        print('院子快速检查：' + json.dumps(result, ensure_ascii=False), flush=True)
        if target := os.environ.get('LESWI_YARD_QUICK_REPORT'):
            pathlib.Path(target).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    unittest.main()
