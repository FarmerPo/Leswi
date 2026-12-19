"""Angle-independent speech bubbles and real door -> own bed -> rise, with all four body rigs."""
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


BUBBLES = r'''
import * as THREE from 'three';
try {
  await window.__waitForYardReady();
  const { makeBubbles } = await import('./yard_bubble.js');
  const canvas = document.querySelector('canvas'), camera = new THREE.PerspectiveCamera(65, innerWidth/innerHeight, .1, 10000);
  const bubbles = makeBubbles(camera, canvas), anchor = new THREE.Vector3(0, 30, 0);
  const text = '这是一段超过一行的对话，侧面和背面看也要保持宽度，不能挤成一字一行。';
  const el = bubbles.show('angle', () => anchor, text, 3600), rows = [];
  const check = (ok, why) => { if (!ok) throw Error(why + ': ' + JSON.stringify(rows)); };
  // Include both side edges and a speaker behind the camera, repeatedly: old auto-width depends on the LAST left.
  for (const angle of [0, 80, 90, 100, 170, 180, 260, 270, 280, 0]) {
    const a = angle*Math.PI/180; camera.position.set(Math.sin(a)*100, 50, Math.cos(a)*100);
    camera.lookAt(new THREE.Vector3(0,30,0)); camera.rotateY(a); camera.updateMatrixWorld(true);
    for (let k=0;k<4;k++) {
      bubbles.update(); const r=el.getBoundingClientRect(); rows.push([angle,r.width,r.height,r.left,r.top]);
      check(r.width>=180 && r.width<=282.01,'bubble width stays readable');
      check(r.left>=11 && r.right<=innerWidth-11 && r.top>=11 && r.bottom<=innerHeight-11,'bubble stays inside viewport');
    }
  }
  check(rows.every(r=>Math.abs(r[1]-rows[0][1])<1 && Math.abs(r[2]-rows[0][2])<1),'angle/edge does not rewrap text');
  bubbles.show('angle',()=>anchor,'好',3600); bubbles.update(); check(el.offsetWidth>=180,'short bubble has a fixed minimum');
  bubbles.hide('angle');
  const first = bubbles.show('a',()=>anchor,'第一句',0.2,'访客甲');
  bubbles.show('a',()=>anchor,'第二句',3600,'访客甲');
  const other = bubbles.show('b',()=>anchor,'我也来了',3600,'访客乙');
  check(first.textContent==='第一句' && other.textContent==='我也来了','two quick lines keep the first');
  const a=first.getBoundingClientRect(), b=other.getBoundingClientRect();
  check(first.checkVisibility() && other.checkVisibility() && (a.bottom<=b.top || b.bottom<=a.top),'shared anchor avoids overlap');
  check(first.dataset.speaker==='访客甲' && other.dataset.speaker==='访客乙','the speaker stays identified');
  await new Promise(resolve=>setTimeout(resolve,250)); bubbles.update();
  check(first.textContent==='第二句','the second line gets its own reading time');
  bubbles.hide('a'); bubbles.hide('b');
  const long = '长句'.repeat(150);
  const part = bubbles.show('c',()=>anchor,long,0.01,'访客丙');
  let read = '';
  for (let i=0; i<6 && bubbles.count; i++) {
    const r=part.getBoundingClientRect();
    check(r.top>=11 && r.bottom<=innerHeight-11,'a long answer fits');
    read+=part.textContent;
    await new Promise(resolve=>setTimeout(resolve,20)); bubbles.update();
  }
  check(read===long && !bubbles.count,'the whole long answer was readable once');
  document.body.textContent='YARD_BUBBLE_ANGLES_OK '+rows.length;
} catch(e) { document.body.textContent='FAILED: '+e.stack; }
'''

BEDS = r'''
import * as THREE from 'three';
const errors=[]; addEventListener('error',e=>errors.push(e.message));
addEventListener('unhandledrejection',e=>errors.push(String(e.reason)));
const realFetch=window.fetch;
try {
  await window.__waitForYardReady(); window.__pause=true;
  const {bedSides}=await import('./yard_bed.js');
  const C=__yardCommands,W=__world,N=__yardNav,H=__YARD.house,m=__YARD.metersPerUnit;
  const owners=['claude','gpt','codex','deepseek'];
  // The reusable harness gives these rigs opaque member ids; identify them explicitly, never infer identity in production.
  const bodies=['Codex','GPT','Claude','DeepSeek'];
  __people.forEach((p,i)=>{p.member=p.name=bodies[i].toLowerCase();p.manual={pos:new THREE.Vector3(210+i*25,0,180),yaw:0,walking:false};});
  __avatar.manual.pos.set(0,0,120);
  const frame=n=>__bench(n,undefined,undefined,false), queue=[],results=[],rows=[];
  const status=()=>document.querySelector('[data-status]')?.textContent;
  const check=(ok,why)=>{if(!ok)throw Error(why+' | '+status()+' | '+JSON.stringify(rows));};
  C.close();
  window.fetch=async(url,opts={})=>{
    const path=new URL(url,location.href).pathname,body=JSON.parse(opts.body||'{}');
    if(!path.startsWith('/api/yard/'))return realFetch(url,opts);
    if(path.endsWith('/result'))results.push(body);
    return new Response(JSON.stringify(path.endsWith('/session')?{page:'beds'}:path.endsWith('/poll')?{commands:queue.splice(0)}:{ok:true}),{status:200});
  };
  C.connect();
  const wait=async ok=>{const end=performance.now()+5000;while(!ok()){if(performance.now()>end)throw Error('command not received');await new Promise(r=>setTimeout(r,20));}};
  await wait(()=>C.state().page);
  const command=async(p,c)=>{
    const id='bed-'+rows.length+'-'+results.length;queue.push({id,member:p.member,...c,deadline:Date.now()/1000+120});
    await wait(()=>C.state().seen.includes(id));
    for(let k=0;k<2200&&!results.some(r=>r.id===id);k++){
      frame(1);if(k%60===0)await new Promise(r=>setTimeout(r,0));
    }
    await wait(()=>results.some(r=>r.id===id));const r=results.find(r=>r.id===id);
    check(['done','arrived'].includes(r.status),id+' '+JSON.stringify(c)+' '+JSON.stringify(r));return r;
  };
  frame(2);
  for(let i=0;i<4;i++){
    const p=__people.find(p=>p.member===owners[i]),bed=W.props.items.find(b=>b.id===`room-${i+1}-bed`),node=bed.lie.point;
    p.manual=null;p.stay=true;p.wrap.position.set(H.doors[i],H.floor,H.z1+.6/m);frame(2);
    const sides=bedSides(node,p,W,N);check(sides.length>0,`room ${i+1} has a reachable bed side`);
    check(C.resolve('床',p)?.thing===bed,`room ${i+1} resolves the nearby real bed, not its zero group origin`);
    if(USE_PHASE_TWO)check(node.userData.exits.length===1&&sides.length===1,`room ${i+1} obeys single-side access`);
    // The real go command must choose an exit, not a nearest cell across the bed or on the window/wall side.
    await command(p,{go:bed.id});
    check(sides.some(s=>s.stand.distanceTo(p.wrap.position)*m<.02),`room ${i+1} walks to an actual bed exit`);
    const at=p.wrap.position.clone();await command(p,{act:'躺下'});frame(180);
    check(p.nav?.lie===node&&p.chair?.userData.lie===node&&node.userData.by===p,`room ${i+1} lies on its own bed, not a generated chair/floor`);
    const head=p.byName.Head.getWorldPosition(new THREE.Vector3()),hips=p.byName.AllBody.getWorldPosition(new THREE.Vector3());
    const pillow=bed.object.localToWorld(node.userData.head.clone());
    check(Math.hypot(head.x-pillow.x,head.z-pillow.z)*m<.2&&Math.abs(head.y-pillow.y)*m<.25,`room ${i+1} head on pillow: `+head.distanceTo(pillow)*m);
    check([head,hips].every(v=>v.x>bed.bounds[0]&&v.x<bed.bounds[2]&&v.z>bed.bounds[1]&&v.z<bed.bounds[3]),`room ${i+1} body stays inside bed`);
    rows.push({room:i+1,body:p.name,side:at.toArray().map(v=>+(v*m).toFixed(3)),pillow:+(head.distanceTo(pillow)*m).toFixed(3)});
    // A normal go makes the held lying action get up first, releases its reservation, then walks away.
    await command(p,{go:`(${H.doors[i]*m},${(H.z1+.6/m)*m})`});frame(2);
    check(!p.bed&&!node.userData.by&&!node.userData.lieSeats.some(s=>s.userData.by),`room ${i+1} releases bed on rise`);
    check(W.standAt(p.wrap.position.x,p.wrap.position.z,N.radius).ok&&p.wrap.position.distanceTo(at)*m>.5,`room ${i+1} gets up and walks away`);
    p.manual={pos:new THREE.Vector3(210+i*25,0,180),yaw:0,walking:false};frame(1);
  }
  // Codex's reported position: between the bed's head and the north window, not teleported to an exit.
  const p=__people.find(p=>p.member==='codex'),bed=W.props.items.find(b=>b.id==='room-3-bed'),node=bed.lie.point;
  const north=N.nodes.filter(c=>c.pos.x>bed.bounds[0]&&c.pos.x<bed.bounds[2]&&c.pos.z<bed.bounds[1]&&c.pos.z>H.z0+H.wall);
  check(north.length>0,'room 3 has the real bed/window gap');
  north.sort((a,b)=>Math.abs(a.pos.x-(bed.bounds[0]+bed.bounds[2])/2)-Math.abs(b.pos.x-(bed.bounds[0]+bed.bounds[2])/2));
  p.manual=null;p.wrap.position.copy(north[0].pos);frame(2);
  const sides=bedSides(node,p,W,N);check(sides.length>0,'room 3 can route out of the bed/window gap');
  const windowFrom=p.wrap.position.clone();await command(p,{act:'躺下'});frame(180);
  check(p.nav?.lie===node&&node.userData.by===p,'Codex walks around the real bed and lies down from the window side');
  rows.push({room:3,fromWindow:true,northGap:+((bed.bounds[1]-H.z0-H.wall)*m).toFixed(3),walk:+(windowFrom.distanceTo(p.nav.stand)*m).toFixed(3)});
  await command(p,{go:`(${H.doors[2]*m},${(H.z1+.6/m)*m})`});frame(2);
  check(!node.userData.by&&!p.bed,'Codex gets up again without leaving a bed reservation');
  check(!errors.length,'page errors: '+errors.join(';'));
  document.body.textContent='YARD_FOUR_BEDS_OK '+JSON.stringify(rows);
}catch(e){document.body.textContent='FAILED: '+e.stack;}
finally{__yardCommands.close();window.fetch=realFetch;}
'''


class YardBubbleBedsTests(unittest.TestCase):
    def edge(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行气泡与四房上床检查')
        return edge

    def test_bubbles_keep_width_at_side_and_back_angles(self):
        out = yard_page.YardFirstPersonTests.run_page(self, self.edge(), BUBBLES, 'YARD_BUBBLE_ANGLES_OK', yard=False)
        print(out)

    def beds(self, phase_two):
        out = yard_page.YardFirstPersonTests.run_page(
            self, self.edge(), BEDS.replace('USE_PHASE_TWO', 'true' if phase_two else 'false'),
            'YARD_FOUR_BEDS_OK', layout={'items': []}, phase_two=phase_two, timeout=240)
        print(out)

    def test_four_bodies_walk_lie_rise_in_current_rooms(self):
        self.beds(False)

    def test_four_bodies_walk_lie_rise_with_single_side_beds(self):
        self.beds(True)


if __name__ == '__main__':
    unittest.main()
