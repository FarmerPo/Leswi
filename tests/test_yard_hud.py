"""The yard's on-screen hints (11-14, user: nothing stays on the screen; hints only when needed, all alike): the clean
screen, "E 互动" beside the member looked at, options kept with her, the camera on P with Esc, M and F3. Isolated page,
no user data or live model calls."""
import re
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class YardHudTests(unittest.TestCase):
    def test_hints_options_camera_and_menus(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子界面检查')
        script = r'''
        import * as THREE from 'three';
        const errors = [];
        addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          window.__pause = true;
          const input=__yardInput, body=__avatar, people=__people, m=__YARD.metersPerUnit, hud=document.querySelector('#yard-input');
          const menu=hud.querySelector('[data-menu]'), field=hud.querySelector('[data-say]'), hint=hud.querySelector('[data-ehint]');
          const canvas=document.querySelector('canvas');
          const frame=n=>__bench(n,undefined,undefined,false);
          const key=(code,opts={},target=window)=>target.dispatchEvent(new KeyboardEvent('keydown',{code,bubbles:true,cancelable:true,...opts}));
          const wait=ms=>new Promise(r=>setTimeout(r,ms));
          let count=0;
          const check=(ok,name)=>{ count++; if (!ok) throw Error(name+': '+hud.querySelector('[data-status]').textContent); };
          const shown=el=>!!el && el.checkVisibility() && getComputedStyle(el).opacity!=='0' && el.getBoundingClientRect().width>0;
          // (what a person sees: every element drawn on the screen that is not the canvas, a fading hint or the bubbles)
          const onScreen=()=>[...document.body.querySelectorAll('button,input,select,#ui,#yard-click-stat,[data-menu] > *')].filter(el=>{
            if (!el.checkVisibility()) return false; const r=el.getBoundingClientRect();
            return r.width>2 && r.height>2 && r.right>0 && r.bottom>0 && r.left<innerWidth && r.top<innerHeight; });

          check(onScreen().length===0,'clean screen: no buttons, panels, boxes or stall line: '+onScreen().map(e=>e.id||e.textContent).join('|'));
          key('F3'); check(shown(document.getElementById('ui')) && shown(document.getElementById('yard-click-stat')),'F3 shows the test panel and stall line');
          key('F3'); check(!shown(document.getElementById('ui')),'F3 hides them again');
          check(Array.isArray(window.__yardStalls),'stalls are still kept while hidden');

          // ---- E 互动: beside the one looked at, gone when one looks away, walks off or a wall comes between
          hud.querySelector('[data-mode]').click(); frame(2);
          people.forEach((p,i)=>{p.manual={pos:new THREE.Vector3(200+i*25,0,160),yaw:0,walking:false};});
          const friend=people[0], fi=0; friend.manual.pos.set(0,0,80); body.manual.pos.set(0,0,116); frame(2);
          input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2); input.watchNow();
          check(input.hinted===fi && hint.classList.contains('show'),'looking at her within reach floats E 互动');
          const hr=hint.getBoundingClientRect(); check(hr.left>innerWidth*0.3 && hr.right<innerWidth && hr.top>0,'the hint sits beside her on the screen');
          input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(300,30,0))); frame(2); input.watchNow();
          check(input.hinted===null && !hint.classList.contains('show'),'looking away takes the hint off');
          body.manual.pos.set(0,0,80+2.6/m); frame(2); input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2); input.watchNow();
          check(input.hinted===null,'too far: no hint');
          body.manual.pos.set(0,0,116); frame(2); input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
          const world=__world, stand=world.standAt;
          world.standAt=(x,z,r)=>Math.abs(z-98)<6?{ok:false,why:'wall'}:stand(x,z,r);
          try { input.watchNow(); check(input.hinted===null,'a wall between: no hint'); }
          finally { world.standAt=stand; }
          friend.nav={phase:'walk'}; input.watchNow(); check(input.hinted===null,'walking: no hint'); friend.nav=null;
          input.watchNow(); check(input.hinted===fi,'hint back when she is free');
          const timing=input.hintTiming;
          check(timing.runs>0 && timing.worst<5,'hint check stays light (worst '+timing.worst.toFixed(3)+' ms)');
          window.__hintWorst=timing.worst;

          // ---- E: the options open beside her, the pointer is let go, walking keys are dropped
          const lock=Object.getOwnPropertyDescriptor(document,'pointerLockElement'), exit=document.exitPointerLock;
          let unlocks=0;
          try {
            Object.defineProperty(document,'pointerLockElement',{configurable:true,value:canvas});
            document.exitPointerLock=()=>{unlocks++;Object.defineProperty(document,'pointerLockElement',{configurable:true,value:null});document.dispatchEvent(new Event('pointerlockchange'));};
            key('KeyW'); key('KeyE'); frame(150);
            check(input.layer==='menu' && unlocks===1,'E opens her options and lets the pointer go');
            const at=input.position.clone(); frame(20); check(input.position.distanceTo(at)<0.01,'walking keys are dropped while the options are open');
          } finally {
            document.exitPointerLock=exit;
            if (lock) Object.defineProperty(document,'pointerLockElement',lock); else delete document.pointerLockElement;
          }
          check([...menu.children].map(b=>b.textContent).join()==='对话,摸头,摸脸,牵手,抱起,从后面搂住','her options, no 叫她过来');
          frame(1); const mr=menu.getBoundingClientRect();
          check(mr.left>=0 && mr.right<=innerWidth && mr.top>=0 && mr.bottom<=innerHeight,'options wholly on the screen');
          check(!hint.classList.contains('show'),'no E hint while her options are open');
          // walked off past 3 m: only her options close
          body.manual.pos.set(0,0,80+3.3/m); frame(2); input.watchNow();
          check(input.layer==='none' && friend.manual!==null && !menu.childElementCount,'walking off 3 m closes only her options');
          check(input.active,'still in first person');
          // she leaves the yard: options close
          body.manual.pos.set(0,0,116); frame(2); input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
          key('KeyE'); frame(150); check(input.layer==='menu','options open again');
          friend.wrap.visible=false; input.watchNow(); friend.wrap.visible=true;
          check(input.layer==='none','she leaves: options close');
          // a pair is not let go by walking off
          input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
          key('KeyE'); frame(150); [...menu.children].find(b=>b.textContent==='牵手').click();
          for (let n=0;n<900&&body.inter?.phase!=='together';n++) frame(1);
          check(body.inter?.phase==='together' && menu.textContent==='放开' && menu.querySelector('button').dataset.key==='Esc','holding hands: only Esc 放开');
          input.watchNow(); check(!!body.inter,'the check does not let go of her hand');
          key('Escape'); frame(120); check(!body.inter && input.layer==='none','Esc lets go');

          // ---- the camera: P counts, nothing else opens meanwhile, Esc calls it off; on the picture Esc only puts it away
          const photo=__yardPhoto; check(!!photo && input.photo===photo,'camera wired to P');
          const hungBefore=photo.hung.size;
          key('KeyP'); await wait(50);
          check(photo.phase==='countdown' && input.layer==='photo','P starts the count');
          for (const code of ['KeyT','Enter','KeyR','KeyM','KeyE','KeyV']) key(code);
          check(input.layer==='photo' && field.closest('form').hidden && !menu.childElementCount && input.active,'nothing else opens during the count');
          key('Escape'); await wait(1300);
          check(!photo.status.busy && photo.phase===null && photo.hung.size===hungBefore && input.layer==='none','Esc in the count takes no photo');
          check(document.getElementById('yard-photo-count').style.display==='none','the count is gone');
          const took=photo.take(); for (let n=0;n<80&&photo.phase!=='preview';n++) await wait(100);
          check(photo.phase==='preview','the picture shows after the count');
          key('Escape'); check(photo.phase===null && document.getElementById('yard-photo-still').style.display==='none' && input.layer!=='photo','Esc on the picture puts it away');
          await took; check(photo.hung.size>=1,'the photo is still hung');

          // ---- M: time and music beside the middle; Esc closes it
          key('KeyM'); check(input.layer==='menu' && [...menu.children].some(b=>b.textContent.startsWith('正午')),'M opens time and music');
          key('Escape'); check(input.layer==='none','Esc closes M');
          // ---- R: kinds, then motions; Esc goes back one step
          key('KeyR'); const kinds=[...menu.children].map(b=>b.textContent);
          key('Digit1'); check(input.layer==='menu' && [...menu.children].map(b=>b.textContent).join()!==kinds.join(),'R: a kind opens its motions');
          key('Escape'); check([...menu.children].map(b=>b.textContent).join()===kinds.join(),'Esc returns to the kinds');
          key('Escape'); check(input.layer==='none','second Esc closes R');
          // ---- V: back to the whole yard, where T still works
          key('KeyV'); check(!input.active,'V returns to the whole yard');
          key('KeyT'); check(input.layer==='talk','T in the whole yard'); key('Escape',{},field);
          check(!errors.length,'no uncaught errors: '+errors.join(';'));
          document.body.removeAttribute('class');
          document.body.textContent='YARD_HUD_OK '+count+' hint '+window.__hintWorst.toFixed(3);
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(
            self, edge, script, 'YARD_HUD_OK', layout={'items': []}, timeout=180)
        print(re.search(r'YARD_HUD_OK[^<]*', out).group(0))


if __name__ == '__main__':
    unittest.main()
