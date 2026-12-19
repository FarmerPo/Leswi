"""What the user does to her on a real yard page reaches Leswi once per thing (user 2026-11-14); isolated page, the
requests are caught in the page, no user data, no model and no Leswi window."""
import re
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class YardUserTouchTests(unittest.TestCase):
    def test_touches_stares_and_getting_down(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子碰触检查')
        script = r'''
        import * as THREE from 'three';
        const errors = [];
        addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          window.__pause = true;
          const input=__yardInput, body=__avatar, hud=document.querySelector('#yard-input'), m=__YARD.metersPerUnit;
          const menu=hud.querySelector('[data-menu]'), status=hud.querySelector('[data-status]');
          const frame=n=>__bench(n,undefined,undefined,false);
          const key=(code,opts={},target=window)=>target.dispatchEvent(new KeyboardEvent('keydown',{code,bubbles:true,cancelable:true,...opts}));
          let count=0;
          const check=(ok,name)=>{ count++; if (!ok) throw Error(name+': '+status.textContent+' layer '+input.layer+' '+JSON.stringify(sent())); };
          const oldFetch=window.fetch, requests=[];
          window.fetch=async (url,opts)=>{
            if (new URL(url,location.href).pathname!=='/api/yard/happened') return oldFetch(url,opts);
            requests.push(JSON.parse(opts.body));
            return new Response('{}',{status:200});
          };
          const sent=(kind)=>requests.filter(r=>!kind||r.kind===kind).map(r=>[r.kind,r.what||'',r.target]);
          const friend=__people[0], who=friend.member;
          __people.forEach((p,i)=>{p.manual={pos:new THREE.Vector3(200+i*25,0,160),yaw:0,walking:false};});
          const place=()=>{ friend.manual.pos.set(0,0,80); friend.manual.yaw=0; body.manual.pos.set(0,0,116); input.position.set(0,0,116); frame(2);
            input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2); };
          const away=()=>{ input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(400,30,0))); frame(4); };
          const open=()=>{ key('KeyE'); frame(150); check(input.layer==='menu','E opens her menu'); };
          const pick=label=>{ const b=[...menu.querySelectorAll('button')].find(b=>b.textContent===label); check(!!b,'menu has '+label); b.click(); };
          const until=(ok,n=900)=>{ for (let i=0;i<n&&!ok();i++) frame(1); return ok(); };
          hud.querySelector('[data-mode]').click(); frame(2);
          check(input.active,'first person');
          place();

          // Looked at for more than 5 s: told then, once (not 5 s later); looking on is the same stare.
          frame(60*4.7);
          check(!sent('stared').length,'not before 5 s');
          frame(60*0.6);
          check(JSON.stringify(sent('stared'))===JSON.stringify([['stared','',who]]),'the stare is told as it passes 5 s');
          frame(60*12);
          check(sent('stared').length===1,'one long look is one stare');

          // A menu open counts nothing.
          away(); place(); open(); frame(60*12);
          check(sent('stared').length===1,'no stare while her menu is open');
          check(sent('approached').length===1 && sent('approached')[0][2]===who,'coming up to her (she turns) is sent once');
          key('Escape'); frame(2); check(input.layer==='none','menu closed');

          // A stare past 5 s, then her menu and a touch: the menu does not take the stare back; the touch is its own.
          away(); place(); frame(60*5.3);
          check(sent('stared').length===2,'stared again after looking away');
          open(); check(sent('stared').length===2,'opening her menu after 5 s keeps the stare');
          pick('摸头');
          check(!sent('touched').length,'walking over to her is not a touch yet');
          // Standing at her side is not yet a touch: the arm takes 0.65 s to reach her head.
          const gap=()=>{ const s=body.pairSpot('右'); return s ? body.byName.RightHand.getWorldPosition(new THREE.Vector3()).distanceTo(s)*m : Infinity; };
          check(until(()=>body.inter?.phase==='together'),'at her side');
          const startGap=gap(); let reachFrames=0;
          check(!sent('touched').length,'standing at her side, the hand on its way, is not a touch yet');
          for (;reachFrames<120&&!sent('touched').length;reachFrames++) frame(1);
          check(sent('touched').length===1,'touched once the hand is there');
          check(reachFrames>=Math.floor(0.65*60)-1 && gap()<0.06 && startGap>0.1,'told when the hand is on her, not when the reach starts: '+reachFrames+' frames, gap '+startGap.toFixed(3)+' -> '+gap().toFixed(3)+' m');
          check(JSON.stringify(sent('touched'))===JSON.stringify([['touched','head',who]]) && ['together'].includes(body.inter?.phase),'told in the frame the hand gets there');
          until(()=>input.layer==='none' && !body.inter); away(); frame(60*6);
          check(sent('stared').length===2 && sent('touched').length===1,'the touch once, the stares as they were');

          // Cancelled on the way, or refused: no touch and no letting go.
          away(); place(); open(); pick('牵手'); frame(3);
          check(body.inter?.phase==='go','still walking over');
          key('Escape'); until(()=>!body.inter && !friend.inter);
          check(sent('touched').length===1 && !sent('released').length,'cancelled on the way: nothing sent');
          window.__refuse(true);
          away(); place(); open(); pick('抱起'); until(()=>!body.inter && !friend.inter && input.layer==='none'); frame(60);
          window.__refuse(false);
          check(sent('touched').length===1 && !sent('released').length,'refused: nothing sent');

          // A pat on the face called off while the hand is still on its way: not a touch.
          away(); place(); open(); pick('摸脸');
          check(until(()=>body.inter?.phase==='together'),'at her side for her face'); frame(20);
          check(gap()>0.06,'the hand is still on its way: '+gap().toFixed(3)+' m');
          key('Escape'); until(()=>!body.inter && !friend.inter); frame(60);
          check(sent('touched').length===1 && !sent('released').length,'called off mid-reach: nothing sent');

          // Face, then hand held and let go: each once, letting go once.
          away(); place(); open(); pick('摸脸'); until(()=>input.layer==='none' && !body.inter);
          check(sent('touched').length===2 && sent('touched')[1][1]==='face','face once');
          away(); place(); open(); pick('牵手');
          check(until(()=>body.inter?.phase==='together'),'hand in hand');
          key('Escape'); until(()=>!body.inter);
          check(sent('touched').length===3 && sent('touched')[2][1]==='hand' && JSON.stringify(sent('released'))===JSON.stringify([['released','hand',who]]),'hand held and let go, each once');

          // Carried and put down by the user.
          away(); place(); open(); pick('抱起');
          check(until(()=>body.inter?.phase==='carry'),'carried');
          check(sent('touched').length===4 && sent('touched')[3][1]==='carry','carry sent once');
          key('Escape'); check(until(()=>!body.inter && !friend.inter),'put down');
          check(sent('released').length===2 && sent('released')[1][1]==='carry','putting down sent once');

          // Carried, she asks to get down herself (as yard_commands asks it): she is set down, her motion plays, the page
          // ends the holding, and nothing says the user let go.
          away(); place(); open(); pick('抱起');
          check(until(()=>body.inter?.phase==='carry' && friend.inter?.phase==='carry'),'carried again');
          const legs=()=>Math.min(...['LeftLowerLeg','RightLowerLeg'].map(n=>friend.byName[n].getWorldPosition(new THREE.Vector3()).y));
          const lifted=legs();
          friend.pendingAct='下来'; frame(1);
          check(friend.rig.layers.act?.name==='下来','her get-down motion plays');
          check(until(()=>!friend.inter && !body.inter),'set down by herself'); frame(90);
          check(legs() < lifted - 0.2/m,'she is on the ground again: '+lifted.toFixed(1)+' -> '+legs().toFixed(1));
          check(status.textContent.includes('自己下来了'),'the page says she got down: '+status.textContent);
          check(sent('released').length===2,'her getting down is not sent as the user letting go');
          frame(120);
          friend.pendingAct='下来'; frame(2);
          check(friend.rig.layers.act?.name!=='下来' && !friend.inter,'not held, there is nothing to get down from');

          check(!errors.length,'no uncaught errors: '+errors.join(';'));
          window.fetch=oldFetch;
          document.body.removeAttribute('class');
          document.body.textContent='YARD_TOUCH_OK '+count;
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(
            self, edge, script, 'YARD_TOUCH_OK', layout={'items': []}, timeout=240)
        print(re.search(r'YARD_TOUCH_OK[^<]*', out).group(0))


if __name__ == '__main__':
    unittest.main()
