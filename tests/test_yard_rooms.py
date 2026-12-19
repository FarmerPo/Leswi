"""Room recipes connected to the real page, with disposable layouts and cache."""
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class YardRoomsTests(unittest.TestCase):
    def test_room_doors_and_saved_states(self):
        self.run_rooms('doors')

    def test_room_curtains_bed_chair_and_lamp(self):
        self.run_rooms('room')

    def test_cold_open_applies_saved_door_and_curtain_to_the_bake(self):
        self.run_rooms('cold')

    def run_rooms(self, scenario):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行房间接入检查')
        script = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const W=__world,P=W.props,H=__YARD.house,m=__YARD.metersPerUnit,N=__yardNav,input=__yardInput,body=__avatar;
          const check=(ok,name)=>{if(!ok)throw Error(name);};
          const frame=n=>__bench(n,undefined,undefined,false);
          const key=code=>dispatchEvent(new KeyboardEvent('keydown',{code,bubbles:true,cancelable:true}));
          const until=(ok,n=700)=>{for(let i=0;i<n&&!ok();i++)frame(1);return ok();};
          __people.forEach((p,i)=>{p.manual={pos:new THREE.Vector3(210+i*25,0,180),yaw:0,walking:false};});
          body.manual.pos.set(0,0,120);frame(1);
          const parts=id=>P.items.filter(p=>p.fixtureId===id);
          check(P.items.filter(p=>p.id.endsWith('-bed')).length===4,'four beds attached');
          check(P.items.filter(p=>p.id.match(/^room-\d-chair$/)).length===4,'four chairs attached');
          check(P.snapshot().fixtures.filter(f=>f.kind==='door').length===8,'eight doorway states');
          if ('SCENARIO' === 'doors') {
          for(let i=0;i<4;i++){
            const id=`room-${i+1}`;
            check(W.dynamicLights.get(id+'-lamp')&&parts(id+'-front').length===1&&parts(id+'-back').length===2,'room parts '+id);
            check(!P.begin(id+'-front-0'),'doors fixed to house');
            check(N.clear(new THREE.Vector3(H.doors[i],H.floor,H.z1+0.3/m),new THREE.Vector3(H.doors[i],H.floor,H.z1-1.2/m)),'front open '+id);
            check(N.clear(new THREE.Vector3(H.backDoors[i],H.floor,H.z0-0.6/m),new THREE.Vector3(H.backDoors[i],H.floor,H.z0+0.7/m)),'balcony open '+id);
          }
          const stored=P.snapshot();
          const closed=structuredClone(stored);closed.fixtures.filter(f=>f.kind==='door').forEach(f=>f.open=false);
          check(await P.load(closed),'apply closed doors');await N.ready;
          for(let i=0;i<4;i++){
            check(!W.standAt(H.doors[i],H.z1-H.wall-H.doorIn,0.2/m).ok,'front closed blocks '+i);
            check(!W.standAt(H.backDoors[i],H.z0+H.wall+0.03/m,0.2/m).ok,'balcony closed blocks '+i);
            const from=new THREE.Vector3(H.doors[i],H.floor,H.z1+0.6/m),to=new THREE.Vector3(H.backDoors[i],H.floor,H.z0+1/m);
            check(!N.route(from,to).length,'closed room unreachable '+i);
          }
          document.querySelector('#yard-input [data-mode]').click();frame(2);
          body.manual.pos.set(H.doors[2],H.floor,H.z1+0.4/m);frame(1);
          input.lookAt(new THREE.Vector3(H.doors[2]-H.doorW/4,H.floor+1.2/m,H.z1-H.wall-H.doorIn));frame(1);key('KeyE');
          const menu=document.querySelector('#yard-input [data-menu]');
          check([...menu.children].some(b=>b.textContent==='敲门'),'door E menu offers knocking: '+JSON.stringify({
            picked:P.pick(__cam)?.prop.id,menu:[...menu.children].map(b=>b.textContent),status:document.querySelector('#yard-input [data-status]').textContent}));
          let knock;const heard=e=>knock=e.detail;addEventListener('yard:knock',heard);
          [...menu.children].find(b=>b.textContent==='敲门').click();removeEventListener('yard:knock',heard);
          check(knock?.room==='room-3'&&input.layer==='none','knock reports the room without a canned answer');
          // Refuse a door opening through a body; then save and reread the reopened doorway.
          body.manual.pos.set(H.doors[2],H.floor,H.z1-H.wall-H.doorIn);frame(1);
          check(!await P.setFixture('room-3-front',{open:true}),'door refuses occupied sweep');
          check(!P.snapshot().fixtures.find(f=>f.id==='room-3-front').open,'failed opening rolled back');
          body.manual.pos.set(0,0,120);frame(1);
          check(await P.setFixture('room-3-front',{open:true}),'open and save front');await N.ready;
          check(await P.load()&&P.snapshot().fixtures.find(f=>f.id==='room-3-front').open,'saved front reloaded');await N.ready;
          check(N.clear(new THREE.Vector3(H.doors[2],H.floor,H.z1+0.3/m),new THREE.Vector3(H.doors[2],H.floor,H.z1-1.2/m)),'reopened doorway clear');
          } else if ('SCENARIO' === 'cold') {
            check(!P.snapshot().fixtures.find(f=>f.id==='room-3-front').open,'cold saved door closed');
            check(!P.snapshot().fixtures.find(f=>f.id==='room-3-north-west').open,'cold saved curtain closed');
            check(!W.standAt(H.doors[2],H.z1-H.wall-H.doorIn,0.2/m).ok,'cold saved door collision');
            check(!W.lightingPending&&JSON.parse(W.lighting.layout).fixtures.find(f=>f.id==='room-3-north-west').open===false,'cold lighting matches saved cloth');
            check(W.info.compute.tiles>0,'cold saved fixture requires a real local bake');
          } else {
          // The open curtain leaves the view through the back glass clear; the closed cloth blocks both directions.
          const id='room-3-north-west',panels=parts(id),I=panels[0].shape.window;
          const centre=new THREE.Vector3(...I.center),axis=new THREE.Vector3(I.axis[0],0,I.axis[1]);
          const through=(offset,reverse=false)=>{
            const at=centre.clone().addScaledVector(axis,offset),normal=new THREE.Vector3(0,0,1);
            const ray=new THREE.Raycaster(at.clone().addScaledVector(normal,(reverse?1:-1)*0.7/m),normal.multiplyScalar(reverse?-1:1),0,1.4/m);
            return ray.intersectObjects(panels.map(p=>p.object),true).length>0;
          };
          check(!through(0),'open curtain gives a clear view');
          const nodes=N.nodes.slice();
          check(await P.setFixture(id,{open:false}),'close curtain');
          for(const off of [-0.4,0,0.4])check(through(off*I.width)&&through(off*I.width,true),'closed opaque cloth both ways '+off);
          check(N.nodes.every((n,i)=>n===nodes[i]),'curtain does not rebuild routes');
          check(await P.load()&&!P.snapshot().fixtures.find(f=>f.id===id).open,'curtain reread closed');
          const lamp=W.dynamicLights.get('room-3-lamp'),power=lamp.k;
          check(await P.setFixture('room-3-lamp',{enabled:false}),'new lamp switches off');check(!lamp.enabled,'actual new lamp off');
          check(await P.setFixture('room-3-lamp',{enabled:true,brightness:0.5}),'new lamp dims');check(Math.abs(lamp.k-power*0.5)<1e-8,'actual new lamp dimmed');
          // Sit and lie via the same E/Esc input used by the user.
          document.querySelector('#yard-input [data-mode]').click();frame(2);
          const chair=P.items.find(p=>p.id==='room-3-chair'),s=chair.seats[0],hip=s.localToWorld(s.userData.sit.clone());
          body.manual.pos.copy(s.getWorldPosition(new THREE.Vector3()));frame(1);input.lookAt(hip);frame(1);key('KeyE');
          check(input.layer==='seat'&&until(()=>input.seated&&body.rig.layers.act?.name==='坐下'),'new chair seated');frame(170);
          check(s.userData.by===body&&!P.begin(chair.id),'chair occupancy bound');key('Escape');
          check(until(()=>input.layer==='none')&&W.standAt(body.manual.pos.x,body.manual.pos.z,N.radius).ok,'chair gets up clear');
          const bed=P.items.find(p=>p.id==='room-3-bed'),node=bed.lie.point,prop=bed.object;
          const exit=node.userData.exits.map(p=>prop.localToWorld(p.clone())).find(p=>W.standAt(p.x,p.z,N.radius).ok);
          check(!!exit,'bed has a clear exit');body.manual.pos.copy(exit);frame(1);
          input.lookAt(prop.localToWorld(node.userData.hip.clone()));frame(1);key('KeyE');
          check(input.layer==='seat'&&node.userData.by===body&&until(()=>input.seated&&body.rig.layers.act?.name==='躺下'),'new bed lies down');frame(300);
          const head=prop.worldToLocal(body.byName.Head.getWorldPosition(new THREE.Vector3())),pillow=node.userData.head;
          check(Math.hypot(head.x-pillow.x,head.z-pillow.z)*m<0.15&&Math.abs(head.y-pillow.y)*m<0.2,'lying head over pillow');
          check(!P.begin(bed.id),'occupied bed cannot move');key('Escape');
          check(until(()=>input.layer==='none')&&!node.userData.by&&W.standAt(body.manual.pos.x,body.manual.pos.z,N.radius).ok,'bed gets up clear');
          // Finish the local bake and verify night uses the new fixture state.
          for(let i=0;i<5000&&__yardTime.busy;i++)await new Promise(requestAnimationFrame);
          check((await __yardTime.set('night')).ok&&!W.lightingPending,'night fixture shadows completed');
          }
          check(!errors.length,'no page errors: '+errors.join(';'));
          document.body.textContent='YARD_ROOMS_OK';
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        layout = {'items': []}
        if scenario == 'cold':
            layout['fixtures'] = [{'id': 'room-3-front', 'kind': 'door', 'open': False},
                                  {'id': 'room-3-north-west', 'kind': 'curtain', 'open': False}]
        yard_page.YardFirstPersonTests.run_page(self, edge, script.replace('SCENARIO', scenario), 'YARD_ROOMS_OK',
                                               layout=layout, cold=scenario == 'cold')
