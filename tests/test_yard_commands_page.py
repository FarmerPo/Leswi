"""院子页面执行家里的指令（yard_commands.test.js）放在真页面里跑：走到某人身边、做动作、按编号只做一次、连接断了就丢下没做完的。后端是页面里的假接口，不碰 Leswi。"""
import re
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class YardCommandsPageTests(unittest.TestCase):
    def test_walk_talk_resume_and_authored_gesture(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法检查走路途中对话与自创动作')
        script = r'''
        import * as THREE from 'three';
        const original = window.fetch;
        try {
          await window.__waitForYardReady();
          const C=__yardCommands, input=__yardInput, p=__people[0], q=__people[1], body=__avatar;
          const frame=n=>__bench(n,undefined,undefined,false), key=code=>dispatchEvent(new KeyboardEvent('keydown',{code,bubbles:true}));
          const hud=document.querySelector('#yard-input'), field=hud.querySelector('[data-say]');
          const check=(ok,why)=>{ if(!ok) throw Error(why+' '+input.layer+' '+hud.querySelector('[data-status]').textContent); };
          const results=[], lines=[], commands=[];
          const until=async ok=>{for(let i=0;i<150&&!ok();i++) await new Promise(r=>setTimeout(r,25));check(ok(),'timeout '+JSON.stringify(results));};
          C.close();
          window.fetch=async (url,opt={})=>{
            const path=new URL(url,location.href).pathname, data=JSON.parse(opt.body || '{}');
            if(!path.startsWith('/api/yard/')) return original(url,opt);
            if(path.endsWith('/result')) results.push(data);
            if(path.endsWith('/happened')) lines.push(data);
            const out=path.endsWith('/session')?{page:'test'}:path.endsWith('/poll')?{commands:commands.splice(0)}:{ok:true};
            return new Response(JSON.stringify(out),{status:200});
          };
          hud.querySelector('[data-mode]').click();
          __people.forEach((a,i)=>{a.stay=true; a.wrap.position.set(180+i*25,0,130);});
          const m=__YARD.metersPerUnit;
          p.wrap.position.set(0,0,6.3/m); q.wrap.position.set(0,0,4.9/m);
          const scene=C.scene();
          check(scene.people[0].where!==scene.people[1].where && scene.people[0].audible.includes(q.member),'nearby across place names');
          p.wrap.position.set(0,0,80); body.manual.pos.set(0,0,116);
          q.wrap.position.set(100,0,80); frame(2);
          commands.push({id:'walk',member:p.member,go:q.member});
          C.connect(); await until(()=>p.nav?.phase==='walk');
          frame(6);
          const aim=()=>{input.lookAt(p.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);};
          aim(); input.watchNow(); check(input.hinted===0,'walker can be selected');
          const route=p.nav, at=p.wrap.position.clone();
          key('KeyE'); frame(340);
          check(input.layer==='menu' && p.nav===route && at.distanceTo(p.wrap.position)<.01 && !results.length,'paused past stall timeout');
          key('Escape'); frame(18);
          check(!route.listening && at.distanceTo(p.wrap.position)>.1,'cancel resumes same route');
          aim();
          const canvas=document.querySelector('canvas'), rect=canvas.getBoundingClientRect();
          const click=()=>{
            const hit=p.wrap.position.clone().add(new THREE.Vector3(0,30,0)).project(__cam);
            canvas.dispatchEvent(new MouseEvent('click',{button:0,bubbles:true,
              clientX:rect.left+(hit.x+1)*rect.width/2,clientY:rect.top+(1-hit.y)*rect.height/2}));
          };
          click(); key('Enter'); check(input.layer==='talk','click walker to talk');
          field.value='等一等'; field.form.requestSubmit(); await until(()=>input.layer==='none');
          check(lines.length===1 && lines[0].kind==='addressed' && lines[0].target===p.member,'only one addressed message');
          check(p.nav===route && route.listening,'holds the route while replying');
          input.receive({member:p.member,expression:'smile'},'好呀'); frame(70);
          check(p.faceRig.cur.blush>.25,'a spoken expression needs no second command');
          check(!route.listening && input.bubbles.text('p0')==='好呀','reply lets the same walk continue');
          for(let i=0;i<1500 && p.nav;i++) frame(1);
          await until(()=>results.length);
          check(results.length===1 && results[0].status==='arrived','one real arrival '+JSON.stringify(results));
          const old=p.byName.RightArm.quaternion.clone();
          commands.push({id:'gesture',member:p.member,act:'自创',keys:[{t:.4,右肩外:70,头歪:12},{t:1,右肩外:20}],expression:'smile'});
          await until(()=>p.rig.layers.gesture);
          frame(25);
          check(p.byName.RightArm.quaternion.angleTo(old)>.5 && p.forceExpr==='smile','authored shoulder and smile reached the body');
          frame(60); await until(()=>results.length===2);
          check(!p.rig.layers.gesture && results[1].status==='done' && p.forceExpr!=='smile','gesture ends once');
          // Keep the player's seat while opening, cancelling and submitting a directed line.
          for (const s of __world.seats) {
            if (s.userData.by) continue;
            body.manual.pos.copy(s.getWorldPosition(new THREE.Vector3())); frame(2);
            input.sitDown(s);
            if (input.layer==='seat') break;
          }
          frame(290); check(input.seated,'player found a seat');
          const seat=body.chair, front=__cam.getWorldDirection(new THREE.Vector3()).setY(0).normalize();
          p.wrap.position.copy(body.wrap.position).addScaledVector(front,1.2/m); frame(2); aim();
          click(); key('Enter'); check(input.layer==='talk','talking while seated');
          key('Escape'); key('Escape'); check(input.seated && seat.userData.by===body,'cancel leaves player seated');
          click(); key('Enter'); field.value='坐着也能聊'; field.form.requestSubmit();
          await until(()=>input.layer==='seat');
          check(lines.at(-1).target===p.member && input.seated && seat.userData.by===body,'directed line from the chair');
          key('KeyE'); frame(300); check(!input.seated,'E still gets up');
          C.close();
          document.body.textContent='YARD_WALK_TALK_OK';
        } catch(e) {document.body.textContent='FAILED: '+e.stack;}
        finally {window.__yardCommands?.close(); window.fetch=original;}
        '''
        yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_WALK_TALK_OK', layout={'items': []})

    def test_stalled_walks_release_commands_and_allow_clicking(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行走路停滞检查')
        script = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        const realFetch = window.fetch;
        try {
          await window.__waitForYardReady();
          if (!window.__ready) throw Error('page not ready');
          window.__pause = true;
          const C = __yardCommands, nav = __yardNav, p = __people[0], input = __yardInput;
          const frame = n => __bench(n, undefined, undefined, false);
          const check = (ok, why) => { if (!ok) throw Error(why); };
          const results = [], queue = [];
          C.close();
          window.fetch = async (url, options = {}) => {
            const path = new URL(url, location.href).pathname, body = JSON.parse(options.body || '{}');
            if (!path.startsWith('/api/yard/')) return realFetch(url, options);
            if (path.endsWith('/result')) results.push(body);
            const answer = path.endsWith('/session') ? { page: 'stall-test' }
              : path.endsWith('/poll') ? { commands: queue.splice(0) } : { ok: true };
            return new Response(JSON.stringify(answer), { status: 200 });
          };
          const until = async (ok) => {
            const end = performance.now() + 5000;
            while (!ok()) { if (performance.now() > end) throw Error('command not received'); await new Promise(r => setTimeout(r, 20)); }
          };
          C.connect(); await until(() => C.state().page);
          const open = { clear: nav.clear };
          nav.clearFor = () => false; nav.routeFor = () => []; nav.clear = () => false;
          // Exercise the real command handoff, shared walking, result and pose loops.
          queue.push({ id: 'blocked-go', member: p.member, go: __people[1].member, deadline: Date.now() / 1000 + 120 });
          await until(() => p.nav?.kind === 'cmd');
          const detour = p.nav, from = detour.pos.clone(), away = from.clone().sub(detour.stand).setY(0).normalize();
          for (let i = 0; i < 360; i++) { detour.pos.addScaledVector(away, 0.2); frame(1); }
          check(p.nav === detour && !results.length, 'command abandoned while moving away from its destination');
          frame(330); await until(() => results.some(r => r.id === 'blocked-go'));
          check(results.find(r => r.id === 'blocked-go').status === 'failed' && !p.nav && !C.state().jobs.length, 'go still busy');
          // (11-16: she sits on a real seat only, so she starts ~2 m from one with the routes working, picks it, and the
          //  routes are blocked again once she has set off)
          const blocked = { clearFor: nav.clearFor, routeFor: nav.routeFor, clear: nav.clear };
          delete nav.clearFor; delete nav.routeFor; nav.clear = open.clear;
          const m = __YARD.metersPerUnit, flat = (a, b) => Math.hypot(a.x - b.x, a.z - b.z) * m;
          const seat = __world.seats.find(s => !s.userData.by && nav.nearest(s.getWorldPosition(new THREE.Vector3()), false)
            && nav.nodes.some(c => { const d = flat(c.pos, s.getWorldPosition(new THREE.Vector3())); return d > 1.5 && d < 2.5; }));
          check(seat, 'no real seat to walk to');
          const start = nav.nodes.find(c => { const d = flat(c.pos, seat.getWorldPosition(new THREE.Vector3())); return d > 1.5 && d < 2.5; }).pos;
          p.wrap.position.copy(start); p.stay = true;
          queue.push({ id: 'blocked-sit', member: p.member, act: '坐下', deadline: Date.now() / 1000 + 120 });
          await until(() => p.pendingAct === '坐下'); frame(1);
          check(p.nav?.phase === 'walk' && p.chair && p.nav.seat === p.chair && p.chair.userData.by === p, 'sit did not start a walk to a real seat');
          const took = p.chair; Object.assign(nav, blocked);
          frame(330); await until(() => results.some(r => r.id === 'blocked-sit'));
          check(results.find(r => r.id === 'blocked-sit').status === 'failed' && !p.nav && !p.chair && !C.state().jobs.length, 'seat command still busy');
          check(!took.userData.by, 'the seat stayed taken after the walk stalled');
          // Fetch and return use the production fetchStep, with isolated reservations.
          for (const phase of ['walk', 'walk2']) {
            const book = { userData: { by: p } }, spot = { by: p }, pos = p.wrap.position.clone();
            p.nav = { kind: 'fetch', phase, mode: 'take', book, spot, pos, yaw: p.wrap.rotation.y,
              stand: pos.clone().add(new THREE.Vector3(100, 0, 0)), back: pos.clone().add(new THREE.Vector3(-100, 0, 0)) };
            frame(330);
            check(!p.nav && !book.userData.by && !spot.by, phase + ' still busy or reserved');
          }
          check(/连续 5 秒移动不到半米/.test(document.querySelector('[data-status]').textContent), 'reason missing');
          // A real click must pass the same busy gate that previously refused her.
          if (!input.active) document.querySelector('#yard-input [data-mode]').click();
          const body = __avatar, at = new THREE.Vector3(0, 0, 100);
          body.manual.pos.copy(at); body.manual.yaw = 0;
          __people.forEach((q, i) => { q.manual = { pos: at.clone().add(new THREE.Vector3(i * 70, 0, -35)), yaw: 0, walking: false }; });
          frame(2);
          const canvas = document.querySelector('canvas'), rect = canvas.getBoundingClientRect();
          const click = () => {
            const point = p.wrap.position.clone().add(new THREE.Vector3(0, 30, 0)).project(__cam);
            canvas.dispatchEvent(new MouseEvent('click', { button: 0, bubbles: true,
              clientX: rect.left + (point.x + 1) * rect.width / 2, clientY: rect.top + (1 - point.y) * rect.height / 2 }));
          };
          input.lookAt(p.wrap.position.clone().add(new THREE.Vector3(0, 30, 0))); frame(2);
          p.nav = { phase: 'walk' }; click();
          check(/正在忙/.test(document.querySelector('[data-status]').textContent), 'click did not reach busy gate');
          const pos = p.wrap.position.clone();
          p.nav = { phase: 'walk', pos, yaw: 0, stand: pos.clone().add(new THREE.Vector3(100, 0, 0)) };
          frame(330); click(); frame(150);
          check(!/正在忙/.test(document.querySelector('[data-status]').textContent) && input.layer === 'menu',
            'click still refused after stall: ' + JSON.stringify({ status: document.querySelector('[data-status]').textContent, layer: input.layer, nav: p.nav?.phase }));
          C.close();
          check(!errors.length, errors.join(';'));
          document.body.textContent = 'YARD_WALK_STALL_OK';
        } catch(e) { document.body.textContent = 'FAILED: ' + e.stack; }
        finally { __yardCommands.close(); window.fetch = realFetch; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_WALK_STALL_OK', layout={'items': []})
        print(out)

    def test_commands_run_once_and_report_on_the_real_page(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子指令检查')
        script = r'''
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const { runYardCommandChecks } = await import('./yard_commands.test.js');
          const checks = await runYardCommandChecks();
          if (errors.length) throw Error('页面报错：'+errors.join(';'));
          document.body.textContent = `YARD_COMMANDS_OK ${checks.length}`;
        } catch(e) { document.body.textContent = 'FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_COMMANDS_OK', layout={'items': []}, timeout=240)
        print(re.search(r'YARD_COMMANDS_OK[^<]*', out).group(0))


if __name__ == '__main__':
    unittest.main()
