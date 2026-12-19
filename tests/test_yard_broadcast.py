"""Broadcast input on an isolated real yard page; no user data or live model calls."""
import re
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class YardBroadcastTests(unittest.TestCase):
    def test_broadcast_shortcut_delivery_and_existing_targeted_talk(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子广播检查')
        script = r'''
        import * as THREE from 'three';
        const errors = [];
        addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          window.__pause = true;
          const input=__yardInput, body=__avatar, hud=document.querySelector('#yard-input');
          const field=hud.querySelector('[data-say]'), form=field.form;
          const label=hud.querySelector('[data-talk-label]'), menu=hud.querySelector('[data-menu]');
          const frame=n=>__bench(n,undefined,undefined,false);
          const key=(code,opts={},target=window)=>target.dispatchEvent(new KeyboardEvent('keydown',{code,bubbles:true,cancelable:true,...opts}));
          const settle=()=>new Promise(r=>setTimeout(r,0));
          let count=0;
          const check=(ok,name)=>{ count++; if (!ok) throw Error(name+': '+hud.querySelector('[data-status]').textContent); };
          const oldFetch=window.fetch, requests=[];
          let fail=false, reject=false, hold=null;
          window.fetch=async (url,opts)=>{
            if (new URL(url,location.href).pathname!=='/api/yard/happened') return oldFetch(url,opts);
            requests.push(JSON.parse(opts.body));
            if (reject) throw Error('isolated network failure');
            if (hold) await hold;
            return new Response('{}',{status:fail?500:200});
          };
          input.position.set(0,0,120);
          __people.forEach((p,i)=>{p.manual={pos:new THREE.Vector3((i-1.5)*18,0,138),yaw:0,walking:false};});
          frame(2);
          const original=__people.map(p=>({manual:p.manual,act:p.rig.layers.act}));
          check(!input.active && input.layer==='none' && !hud.querySelector('[data-broadcast]') && !document.getElementById('yard-photo-btn')?.checkVisibility(),'no broadcast or photo button on the screen');
          for (const opts of [{ctrlKey:true},{altKey:true},{metaKey:true},{repeat:true},{isComposing:true},{keyCode:229}]) {
            key('KeyT',opts); check(input.layer==='none','shortcut ignores modifier/repeat/composition '+JSON.stringify(opts));
          }
          const editor=document.createElement('div'); editor.contentEditable='true'; document.body.append(editor);
          key('KeyT',{},editor); check(input.layer==='none','editable content owns T'); editor.remove();
          const select=hud.querySelector('[data-self-motion]');
          key('KeyT',{},select); check(input.layer==='none','select owns T');
          key('KeyT');
          check(input.layer==='talk' && document.activeElement===field && label.textContent==='对大家说' && field.getAttribute('aria-label')==='对大家说','T opens labeled focused broadcast without selecting anyone');
          check(__people.every((p,i)=>p.manual===original[i].manual && p.rig.layers.act===original[i].act),'opening broadcast leaves member choices alone');
          field.value='   '; form.requestSubmit(); await settle(); check(requests.length===0,'blank broadcast ignored');
          field.value='大家过来拍照了';
          field.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));
          form.requestSubmit(); await settle(); check(requests.length===0,'IME composition cannot submit');
          key('Escape',{isComposing:true},field); check(input.layer==='talk','IME Escape does not close input');
          field.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}));
          form.requestSubmit(); await settle();
          const event=requests.at(-1);
          check(requests.length===1 && event.kind==='say' && !Object.hasOwn(event,'target') && event.text==='大家过来拍照了','broadcast sends exactly one say without target');
          check(event.place.join()==='0,120' && __people.every(p=>event.perceivers[p.member]?.clear),'existing bridge includes player position and all nearby members');
          check(field.value==='' && input.layer==='none' && form.hidden && hud.querySelector('[data-status]').textContent==='你对大家说：大家过来拍照了','successful send clears, closes and confirms broadcast');
          check(input.receive({member:__people[0].member},'来了') && input.receive({member:__people[1].member},'我也来'),'different members can reply after a broadcast');
          key('Enter'); check(input.layer==='talk' && label.textContent==='对大家说','Enter also opens broadcast');
          key('Escape',{},field); check(input.layer==='none' && form.hidden,'Esc closes standalone broadcast');
          frame(60);
          check(!document.querySelector('#yard-bubbles').textContent.includes('（测试回复）'),'broadcast does not invent member replies');
          key('KeyH'); key('KeyT');
          check(!document.body.classList.contains('yard-ui-hidden') && getComputedStyle(hud).display!=='none','T reveals input even when HUD was hidden');
          key('Escape',{},field);
          key('KeyT'); check(input.layer==='talk' && label.textContent==='对大家说','T opens broadcast again');
          const address=location.href, noToken=new URL(address); noToken.searchParams.delete('t');
          history.replaceState(null,'',noToken); const beforeNoToken=requests.length;
          field.value='单独页面不冒充发出'; form.requestSubmit(); await settle();
          check(requests.length===beforeNoToken && field.value==='单独页面不冒充发出','standalone page preserves unsent draft');
          history.replaceState(null,'',address);
          fail=true; field.value='失败后保留'; form.requestSubmit(); await settle();
          check(field.value==='失败后保留' && !field.readOnly && hud.querySelector('[data-status]').textContent.includes('没能发出去'),'HTTP failure preserves editable draft');
          fail=false; reject=true; form.requestSubmit(); await settle();
          check(field.value==='失败后保留' && !field.readOnly,'network failure preserves draft'); reject=false;
          let release; hold=new Promise(r=>{release=r;});
          const before=requests.length; form.requestSubmit(); form.requestSubmit();
          check(requests.length===before+1 && field.readOnly,'pending submission cannot send twice');
          key('Escape',{},field); key('KeyT'); field.value='新草稿';
          release(); hold=null; await settle();
          check(field.value==='新草稿' && !field.readOnly,'late old response cannot clear new draft');
          key('Escape',{},field);
          hud.querySelector('[data-mode]').click(); frame(2);
          const canvas=document.querySelector('canvas'), lock=Object.getOwnPropertyDescriptor(document,'pointerLockElement'), exit=document.exitPointerLock;
          let unlocks=0;
          try {
            Object.defineProperty(document,'pointerLockElement',{configurable:true,value:canvas});
            document.exitPointerLock=()=>{unlocks++;Object.defineProperty(document,'pointerLockElement',{configurable:true,value:null});document.dispatchEvent(new Event('pointerlockchange'));};
            key('KeyW'); key('KeyT');
            check(input.active && unlocks===1 && input.layer==='talk' && document.activeElement===field,'first-person T releases pointer lock and focuses input');
            const at=input.position.clone(); frame(20);
            check(input.position.distanceTo(at)<0.01,'opening broadcast releases movement keys');
            for (const code of ['KeyW','KeyT','KeyE','Enter']) key(code,{},field);
            check(input.layer==='talk' && input.position.distanceTo(at)<0.01,'typing cannot activate walking or interaction');
            key('Escape',{},field); check(input.active && input.layer==='none','Esc closes broadcast without leaving first person');
          } finally {
            document.exitPointerLock=exit;
            if (lock) Object.defineProperty(document,'pointerLockElement',lock); else delete document.pointerLockElement;
          }
          // Keep the existing approach -> E -> menu -> Enter -> directed talk path.
          __people.forEach((p,i)=>{p.manual.pos.set(200+i*25,0,160);});
          const friend=__people[0]; friend.manual.pos.set(0,0,80); body.manual.pos.set(0,0,116); frame(2);
          input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
          key('KeyE'); frame(150);
          check(input.layer==='menu' && menu.firstElementChild.textContent==='对话','approach and E still opens member menu');
          key('Enter');
          check(input.layer==='talk' && label.textContent.includes(friend.name),'menu Enter still selects directed talk');
          field.value='只对你说'; form.requestSubmit(); await settle();
          check(requests.at(-1).kind==='addressed' && requests.at(-1).target===friend.member,'original directed talk keeps exact target');
          check(input.layer==='none' && form.hidden,'directed send closes the box and her options');
          check(input.receive({member:friend.member},'你好'),'directed reply still works');
          input.lookAt(friend.wrap.position.clone().add(new THREE.Vector3(0,30,0))); frame(2);
          key('KeyE'); frame(150); key('Enter');
          fail=true; field.value='没发出去'; form.requestSubmit(); await settle(); fail=false;
          check(input.layer==='talk' && field.value==='没发出去' && !field.readOnly && hud.querySelector('[data-status]').textContent.includes('没能发出去'),'directed failure keeps the words in the open box');
          key('Escape',{},field); check(input.layer==='menu','directed Esc returns to member menu');
          key('Escape'); frame(2); check(input.layer==='none','second Esc releases member selection');
          check(!errors.length,'no uncaught errors: '+errors.join(';'));
          window.fetch=oldFetch;
          // H's DOMTokenList toggle leaves class=""; restore the clean test body for run_page's completion marker.
          document.body.removeAttribute('class');
          document.body.textContent='YARD_BROADCAST_OK '+count;
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        out = yard_page.YardFirstPersonTests.run_page(
            self, edge, script, 'YARD_BROADCAST_OK', layout={'items': []}, timeout=180)
        print(re.search(r'YARD_BROADCAST_OK[^<]*', out).group(0))


if __name__ == '__main__':
    unittest.main()
