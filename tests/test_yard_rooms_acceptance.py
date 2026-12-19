"""DeepSeek's acceptance checks for the room doors and the bed/chair interactions.

These do not repeat tests/test_yard_rooms.py: the whole doorway width is sampled, not just
its centre line; the closed leaves' seam and the sliding balcony door's three depths are
scanned; each leaf's collision rectangle must actually travel with the leaf (open -> out of
the doorway, closed -> owning it); all four rooms must become unreachable when shut and
reachable again when reopened; the door-side no-furniture zone must refuse a chair; and the
four chairs/beds are judged by their data as well as by actually sitting, lying and rising.
"""
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


DOORS = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const W=__world,P=W.props,H=__YARD.house,m=__YARD.metersPerUnit,N=__yardNav,body=__avatar;
          const check=(ok,name)=>{if(!ok)throw Error(name);};
          const frame=n=>__bench(n,undefined,undefined,false);
          __people.forEach((p,i)=>{p.manual={pos:new THREE.Vector3(210+i*25,0,180),yaw:0,walking:false};});
          body.manual.pos.set(0,0,120);frame(1);
          // A piece's collision rectangle owns (x,z) strictly; the doorway centre is split by two leaves.
          const covers=(b,x,z,slack=0)=>x>b[0]-slack&&x<b[2]+slack&&z>b[1]-slack&&z<b[3]+slack;
          const leaves=id=>P.items.filter(p=>p.fixtureId===id);
          const frontZ=H.z1-H.wall-H.doorIn, backZ=H.z0+H.wall;
          // Every room has a clear standing spot to route to, found from the doorway inwards.
          const spotOf=([a,b])=>{const seen={};
            for(let z=H.z1-H.wall-0.9/m;z>H.z0+H.wall+1.4/m;z-=0.2/m)
              for(let x=a+0.5/m;x<b-0.5/m;x+=0.2/m){
                const at=W.standAt(x,z,N.radius);
                if(at.ok)return {spot:new THREE.Vector3(x,at.y,z)};
                const k=at.why||'edge';seen[k]=(seen[k]||0)+1;}
            return {seen};};

          // ---- open: the doorway can be walked across its usable width, and the leaves stand out of it ----
          // Measured: the 1.4 m opening passes a body (0.2 m radius) between -0.4 m and +0.4 m from the
          // centre line; at +-0.5 m the body stands inside the opening but the outer face clips it, so the
          // usable clear width is 1.2 m (two holding hands take 0.91 m). The door casing eats the rest.
          const scan=i=>{const x=H.doors[i],out=[];
            for(let k=-7;k<=7;k++){const off=k*0.1/m,ox=x+off;
              const at=W.standAt(ox,frontZ,N.radius),ok=N.clear(new THREE.Vector3(ox,H.floor,H.z1+0.35/m),new THREE.Vector3(ox,H.floor,frontZ-1.0/m));
              let stop=null;
              for(let z=H.z1+0.35/m;z>frontZ-1.0/m;z-=0.05/m){const s=W.standAt(ox,z,N.radius);
                if(!s.ok){stop=[((H.z1-z)*m).toFixed(2),s.why];break;}}
              const leaf=leaves(`room-${i+1}-front`).some(p=>covers(p.bounds,ox,frontZ));
              const near=(b,x,z)=>{const nx=Math.max(b[0],Math.min(x,b[2])),nz=Math.max(b[1],Math.min(z,b[3]));
                return (x>b[0]&&x<b[2]&&z>b[1]&&z<b[3])||(nx-x)**2+(nz-z)**2<N.radius*N.radius;};
              let far=null;
              for(let z=H.z1+0.35/m;z>frontZ-1.0/m;z-=0.05/m)
                for(const p of P.items) if(!p.noCollision&&!p.book&&near(p.bounds,ox,z)&&!far) far=[p.id,p.bounds.map(v=>+(v*m).toFixed(2))];
              out.push([(off*m).toFixed(1),at.ok,at.why||'',ok,stop,leaf,far]);}
            return out;};
          for(let i=0;i<4;i++){
            const x=H.doors[i], outside=H.z1+0.35/m, inside=frontZ-0.6/m;
            for(const off of [-0.4,-0.2,0,0.2,0.4]){
              const at=W.standAt(x+off/m,frontZ,N.radius);
              check(at.ok,`front open floor ${i} ${off}: ${at.why||''} ${JSON.stringify(scan(i))}`);
              check(N.clear(new THREE.Vector3(x+off/m,H.floor,outside),new THREE.Vector3(x+off/m,H.floor,inside)),
                `front open walk ${i} ${off} ${JSON.stringify(scan(i))}`);
            }
            const parts=leaves(`room-${i+1}-front`);
            check(parts.length===1&&parts[0].shape.kind==='pocket',`single pocket front leaf ${i}`);
            check(!parts.some(p=>covers(p.bounds,x,frontZ)),`open front leaves leave the doorway ${i}`);
            const back=leaves(`room-${i+1}-back`);
            check(back.length===2,`balcony leaves ${i}`);
            check(!back.some(p=>covers(p.bounds,H.backDoors[i],backZ+0.05/m)),`open slider leaves the doorway ${i}`);
            // The bed's near end sits 1.0 m inside the balcony door, so cross the opening itself.
            for(const off of [-0.4,0,0.4]){
              const bx=H.backDoors[i]+off/m;
              check(W.standAt(bx,backZ+0.1/m,N.radius).ok,`balcony open floor ${i} ${off}`);
              check(N.clear(new THREE.Vector3(bx,H.floor,backZ-0.45/m),new THREE.Vector3(bx,H.floor,backZ+0.55/m)),
                `balcony open walk ${i} ${off}`);
            }
          }

          // ---- closed: no gap anywhere across the doorway, at three depths; the leaves own it ----
          // (the spot to route to is taken now, while the doors are open: an open leaf stands inside the room, so a spot
          //  found with the doors shut can sit exactly where a leaf swings back to -- it must be clear in both states)
          const spots=[];
          for(let i=0;i<4;i++){ const found=spotOf(H.rooms[i]);
            check(found.spot,`room ${i+1} has a clear inside spot ${JSON.stringify(found.seen)}`); spots.push(found.spot); }
          const open=P.snapshot(), closed=structuredClone(open);
          closed.fixtures.filter(f=>f.kind==='door').forEach(f=>f.open=false);
          check(await P.load(closed),'apply closed doors');await N.ready;
          // The 0.45 m deep reveal outside a closed leaf is still floor: one may stand in it, not pass.
          for(let i=0;i<4;i++){
            for(let k=-13;k<=13;k++){
              const x=H.doors[i]+k*0.05/m;
              for(const z of [frontZ+0.15/m, frontZ, frontZ-0.15/m])
                check(!W.standAt(x,z,N.radius).ok,`closed front has a gap ${i} ${k} ${(z*m).toFixed(2)}`);
              for(const off of [-0.5,-0.25,0,0.25,0.5])
                check(!N.clear(new THREE.Vector3(H.doors[i]+off/m,H.floor,H.z1+0.35/m),
                  new THREE.Vector3(H.doors[i]+off/m,H.floor,frontZ-0.9/m)),`closed front lets a body through ${i} ${k}`);
            }
            const parts=leaves(`room-${i+1}-front`);
            for(const side of [-0.02,0.02]) check(parts.some(p=>covers(p.bounds,H.doors[i]+side/m,frontZ)),
              `closed front leaves own the doorway ${i} ${side}`);
            for(let k=-13;k<=13;k++){
              const x=H.backDoors[i]+k*0.05/m;
              for(const z of [backZ+0.02/m,backZ+0.10/m,backZ+0.20/m])
                check(!W.standAt(x,z,N.radius).ok,`closed balcony has a gap ${i} ${k}`);
            }
            const slider=leaves(`room-${i+1}-back`);
            check([-0.02,0.02].every(s=>slider.some(p=>covers(p.bounds,H.backDoors[i]+s/m,backZ+0.03/m))),
              `closed slider owns the balcony ${i} ${JSON.stringify(slider.map(p=>p.bounds.map(v=>+(v*m).toFixed(2))))}`);
          }
          // All four rooms are sealed: nothing routes in from the gallery.
          for(let i=0;i<4;i++){
            const out=new THREE.Vector3(H.doors[i],H.floor,H.z1+0.55/m);
            check(N.route(out,spots[i].clone()).length===0,`closed room ${i+1} is still reachable`);
          }
          // A body in the leaf's sweep refuses the change and nothing is saved.
          body.manual.pos.set(H.doors[0],H.floor,frontZ-0.2/m);frame(1);
          check(!await P.setFixture('room-1-front',{open:true}),'door refuses to open over a body in its sweep');
          check(!P.snapshot().fixtures.find(f=>f.id==='room-1-front').open,'refused opening left no trace');
          body.manual.pos.set(0,0,120);frame(1);

          // ---- open again: every room routes in once more ----
          check(await P.load(open),'reopen doors');await N.ready;
          for(let i=0;i<4;i++){
            const out=new THREE.Vector3(H.doors[i],H.floor,H.z1+0.55/m);
            check(N.route(out,spots[i].clone()).length>0,`reopened room ${i+1} is reachable again`);
          }

          // ---- the door-side no-furniture zone refuses a chair, but an empty room floor takes it ----
          const chair=P.items.find(p=>p.id==='room-3-chair');
          const why=()=>document.querySelector('#yard-props [role=status]')?.textContent||'';
          check(P.begin(chair.id),'pick the chair up');
          check(!P.preview(H.doors[2],frontZ,0),'chair may not stand in the doorway');
          // Pocket doors retain the doorway itself, but no longer reserve the old inward swing strip.
          const [a,b]=H.rooms[2];
          let fits=null;
          for(let z=frontZ-1.0/m;z>H.z0+H.wall+0.6/m&&!fits;z-=0.1/m)
            for(let x=a+0.4/m;x<b-0.4/m;x+=0.1/m) if(P.preview(x,z,0)){fits=[x,z];break;}
          check(fits,'chair still fits on clear room floor: '+why());
          check(P.preview(H.doors[2],frontZ-0.85/m,0),'former swing strip is available for furniture');
          P.cancel();frame(1);

          check(!errors.length,'no page errors: '+errors.join(';'));
          document.body.textContent='YARD_ROOMS_ACCEPT_OK';
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''


SIT = r'''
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
          const up=code=>dispatchEvent(new KeyboardEvent('keyup',{code,bubbles:true}));
          const until=(ok,n=800)=>{for(let i=0;i<n&&!ok();i++)frame(1);return ok();};
          const status=()=>document.querySelector('#yard-input [data-status]').textContent;
          const mm=v=>+(v*m).toFixed(2);
          __people.forEach((p,i)=>{p.manual={pos:new THREE.Vector3(210+i*25,0,180),yaw:0,walking:false};});
          await P.ready;
          // E and the walking keys only answer the player's own body, so start in first person at the first chair.
          const first=P.items.find(p=>p.id==='room-1-chair');
          body.manual.pos.copy(first.seats[0].getWorldPosition(new THREE.Vector3()));frame(1);
          document.querySelector('#yard-input [data-mode]').click();frame(2);
          check(input.active,'first person is on');
          // Leave the seat by walking, aiming back the way one came; report the best step out.
          const leave=aim=>{const before=body.wrap.position.clone();let moved=0;
            for(const code of ['KeyS','KeyA','KeyD','KeyW']){input.lookAt(aim);frame(1);key(code);frame(60);up(code);
              moved=body.wrap.position.distanceTo(before)*m;if(moved>0.3)break;}
            return moved;};

          // ---- every room's chair: E sits, the seat is taken, Esc stands, and one can walk off ----
          for(let i=0;i<4;i++){
            const chair=P.items.find(p=>p.id===`room-${i+1}-chair`), s=chair.seats[0];
            const stand=s.getWorldPosition(new THREE.Vector3()), hip=s.localToWorld(s.userData.sit.clone());
            check(W.standAt(stand.x,stand.z,N.radius).ok,`room ${i+1} chair: the spot in front is clear to stand on`);
            body.manual.pos.copy(stand);frame(1);
            input.lookAt(hip);frame(1);key('KeyE');
            check(input.layer==='seat',`room ${i+1} chair: E starts sitting: `+status());
            check(until(()=>input.seated&&body.rig.layers.act?.name==='坐下'),`room ${i+1} chair: reaches the seated pose: `+status());
            frame(170);
            const yaw=new THREE.Euler().setFromQuaternion(s.getWorldQuaternion(new THREE.Quaternion()),'YXZ').y;
            const turn=Math.atan2(Math.sin(body.wrap.rotation.y-yaw),Math.cos(body.wrap.rotation.y-yaw));
            check(s.userData.by===body,`room ${i+1} chair: the seat is taken`);
            check(body.wrap.position.distanceTo(stand)*m<0.5&&Math.abs(turn)<0.01,
              `room ${i+1} chair: sits down on the seat, facing its way (${mm(body.wrap.position.distanceTo(stand))} m, ${turn.toFixed(3)} rad)`);
            check(!P.begin(chair.id),`room ${i+1} chair: a taken chair cannot be moved`);
            key('Escape');
            check(until(()=>input.layer==='none')&&!s.userData.by,`room ${i+1} chair: Esc stands up: `+status());
            check(W.standAt(body.manual.pos.x,body.manual.pos.z,N.radius).ok,`room ${i+1} chair: stands somewhere free`);
            check(P.begin(chair.id)&&P.cancel(),`room ${i+1} chair: a free chair can be picked up and put back`);
            check(leave(hip)>0.3,`room ${i+1} chair: can walk away after standing`);
          }

          // ---- every room's bed: E lies down from a clear side, the head lands on the pillow, Esc gets up ----
          for(let i=0;i<4;i++){
            const bed=P.items.find(p=>p.id===`room-${i+1}-bed`), node=bed.lie.point, prop=bed.object, r=node.userData.rect;
            const middle=prop.localToWorld(new THREE.Vector3((r[0]+r[2])/2,node.position.y,(r[1]+r[3])/2));
            const hip=prop.localToWorld(node.userData.hip.clone());
            const exits=node.userData.exits.map(p=>prop.localToWorld(p.clone()));
            const clear=exits.map(p=>!!W.standAt(p.x,p.z,N.radius).ok);
            check(clear.some(Boolean),`room ${i+1} bed: at least one side is clear to get up on`);
            const used=exits[clear.indexOf(true)];
            body.manual.pos.copy(used);frame(1);
            input.lookAt(hip);frame(1);key('KeyE');
            check(input.layer==='seat',`room ${i+1} bed: E starts lying down: `+status());
            check(node.userData.by===body,`room ${i+1} bed: the bed is taken`);
            check(until(()=>input.seated&&body.rig.layers.act?.name==='躺下'),`room ${i+1} bed: reaches the lying motion: `+status());
            frame(300);
            const head=prop.worldToLocal(body.byName.Head.getWorldPosition(new THREE.Vector3())),pillow=node.userData.head;
            check(Math.hypot(head.x-pillow.x,head.z-pillow.z)*m<0.15&&Math.abs(head.y-pillow.y)*m<0.2,
              `room ${i+1} bed: the head rests on the pillow (off by ${mm(head.x-pillow.x)}, ${mm(head.z-pillow.z)}, ${mm(head.y-pillow.y)} m)`);
            check(!P.begin(bed.id),`room ${i+1} bed: a taken bed cannot be moved`);
            key('Escape');
            check(until(()=>input.layer==='none')&&!node.userData.by,`room ${i+1} bed: Esc gets up: `+status());
            check(W.standAt(body.manual.pos.x,body.manual.pos.z,N.radius).ok,`room ${i+1} bed: gets up somewhere free`);
            check(exits.some(e=>e.distanceTo(body.manual.pos)<0.2),`room ${i+1} bed: gets up at one of the bed's own sides`);
            check(leave(middle)>0.3,`room ${i+1} bed: can walk away after getting up`);
          }

          // ---- where the pieces stand: the three basics are still there, every extra stays inside its own walls, and
          //  what a room file puts outside its door stays in front of its own room, off the doorway and off the gallery
          //  path. Counts are not fixed any more: a room file may add pieces (pieces[]) and outside things (outside[]) ----
          const overlaps=(x,y)=>x[0]<y[2]-0.01&&x[2]>y[0]+0.01&&x[1]<y[3]-0.01&&x[3]>y[1]+0.01;
          const frontZ=H.z1-H.wall-H.doorIn, pad=0.4/m, backWall=H.z0+H.wall;
          const insideId=id=>/^room-\d+-(bed|chair|lamp|extra-\d+)$/.test(id);
          const outsideId=id=>/^room-\d+-out-\d+$/.test(id);
          for(let i=0;i<4;i++){
            const [a,b]=H.rooms[i], mine=P.items.filter(p=>p.id.startsWith(`room-${i+1}-`)&&!p.fixed);
            const pieces=mine.filter(p=>insideId(p.id)), beyond=mine.filter(p=>outsideId(p.id));
            check(pieces.length+beyond.length===mine.length,`room ${i+1}: every piece is either in the room or outside it: `+mine.map(p=>p.id));
            for(const kind of ['bed','chair','lamp'])
              check(pieces.some(p=>p.id===`room-${i+1}-${kind}`),`room ${i+1} keeps its ${kind}: `+pieces.map(p=>p.id));
            const doorway=[H.doors[i]-H.doorW/2-pad,frontZ-0.85/m,H.doors[i]+H.doorW/2+pad,H.z1+1.0/m];
            for(const p of pieces){
              const q=p.bounds;
              check(q[0]>a-1e-6&&q[2]<b+1e-6&&q[1]>backWall-1e-6&&q[3]<frontZ+1e-6,
                `room ${i+1}: ${p.label} stands inside its own walls (${q.map(v=>mm(v))})`);
              check(!overlaps(q,doorway),`room ${i+1}: ${p.label} keeps off the front doorway (${q.map(v=>mm(v))})`);
              check(!overlaps(q,[H.backDoors[i]-H.doorW-pad,H.z0-1.0/m,H.backDoors[i]+H.doorW+pad,backWall+pad]),
                `room ${i+1}: ${p.label} keeps off the balcony door (${q.map(v=>mm(v))})`);
            }
            for(const p of beyond){
              const q=p.bounds;
              check(q[0]>a-1e-6&&q[2]<b+1e-6,`room ${i+1}: ${p.label} stands in front of its own room (${q.map(v=>mm(v))})`);
              check(q[1]>H.z1-1e-6,`room ${i+1}: ${p.label} stands in the gallery, not in the wall (${q.map(v=>mm(v))})`);
              check(q[3]<H.z1+2.0/m+1e-6,`room ${i+1}: ${p.label} stays on the gallery (${q.map(v=>mm(v))})`);
              check(!overlaps(q,doorway),`room ${i+1}: ${p.label} keeps the front doorway clear (${q.map(v=>mm(v))})`);
            }
            const all=[...pieces,...beyond];
            for(let x=0;x<all.length;x++)for(let y=x+1;y<all.length;y++)
              check(!overlaps(all[x].bounds,all[y].bounds),
                `room ${i+1}: ${all[x].label} and ${all[y].label} do not overlap`);
          }

          check(!errors.length,'no page errors: '+errors.join(';'));
          document.body.textContent='YARD_ROOMS_SIT_OK';
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''


class YardRoomsAcceptanceTests(unittest.TestCase):
    def test_chairs_and_beds_used_in_every_room(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行房间互动检查')
        yard_page.YardFirstPersonTests.run_page(self, edge, SIT, 'YARD_ROOMS_SIT_OK',
                                               layout={'items': []}, timeout=300)

    def test_doorways_open_closed_and_routing(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行门口通行检查')
        # (11-12 it timed out at 90 s in three publishes and the ceiling went to 180. What ran out was not this page: the
        #  90 s also had to cover baking the whole yard into the shared cache first. The bake now comes before the page,
        #  with its own ceiling -- test_yard_first_person.BAKE_TIMEOUT -- so the default is enough again: measured 11-13,
        #  42-48 s alone, 51-58 s beside two other yard groups.)
        yard_page.YardFirstPersonTests.run_page(self, edge, DOORS, 'YARD_ROOMS_ACCEPT_OK', layout={'items': []})
