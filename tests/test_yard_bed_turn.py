"""A bed works like a chair: moved and turned, one still lies down on it and gets up beside it.

11-09, user: beds (and whatever else one uses) should behave like the chairs -- moved to another spot or turned
another way, they still work. Measured before writing this: the lying code already reads the bed's own hip, pillow and
getting-up spots, so a turned bed lies true. This keeps it so. Each quarter turn is tried in the first room that has
space for it, from every side that is clear; the head must land on the pillow, the body must lie inside the bed with
its hips on the mattress, and getting up must leave one standing at one of the bed's own sides.
"""
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


TURN = r'''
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
          const until=(ok,n=800)=>{for(let i=0;i<n&&!ok();i++)frame(1);return ok();};
          const status=()=>document.querySelector('#yard-input [data-status]').textContent;
          const mm=v=>+(v*m).toFixed(2);
          __people.forEach((p,i)=>{p.manual={pos:new THREE.Vector3(210+i*25,0,180),yaw:0,walking:false};});
          await P.ready;
          const chair=P.items.find(p=>p.id==='room-1-chair');
          body.manual.pos.copy(chair.seats[0].getWorldPosition(new THREE.Vector3()));frame(1);
          document.querySelector('#yard-input [data-mode]').click();frame(2);
          check(input.active,'first person is on');

          // A spot in the room where the bed fits at this turn, nearest the room's middle first.
          const spotFor=(bed,i,rot)=>{
            const [a,b]=H.rooms[i], cx=(a+b)/2, cz=(H.z0+H.z1)/2, tries=[];
            for(let dz=-2.5;dz<=2.5;dz+=0.1)for(let dx=-2;dx<=2;dx+=0.1)tries.push([dx,dz]);
            tries.sort((p,q)=>Math.hypot(...p)-Math.hypot(...q));
            for(const [dx,dz] of tries){
              const x=cx+dx/m, z=cz+dz/m;
              if(x<a||x>b)continue;
              check(P.begin(bed.id),`room ${i+1}: pick the bed up: `+status());
              const ok=P.preview(x,z,rot);P.cancel();
              if(ok)return [x,z];
            }
            return null;};
          const inside=(bounds,v)=>v.x>bounds[0]&&v.x<bounds[2]&&v.z>bounds[1]&&v.z<bounds[3];
          const turns=new Set(), sides={};
          for(const rot of [0,90,180,270]){
            for(let i=0;i<4&&!turns.has(rot);i++){
              const bed=P.items.find(p=>p.id===`room-${i+1}-bed`), node=bed.lie.point, prop=bed.object;
              const at=spotFor(bed,i,rot); if(!at)continue;
              const moved=await P.move({id:bed.id,x:at[0],z:at[1],rotation:rot});
              check(moved.ok&&moved.rotation===rot,`room ${i+1}: the bed turns to ${rot}: ${moved.reason||moved.rotation}`);
              frame(1);
              const exits=node.userData.exits.map(p=>prop.localToWorld(p.clone()));
              const hipAt=prop.localToWorld(node.userData.hip.clone()), pillowAt=prop.localToWorld(node.userData.head.clone());
              // the bed's own long way, head end first, as the room sees it now
              const along=Math.atan2(pillowAt.x-hipAt.x,pillowAt.z-hipAt.z);
              for(let side=0;side<2;side++){
                const e=exits[side];
                if(!W.standAt(e.x,e.z,N.radius).ok)continue;
                const tag=`room ${i+1} bed at ${rot}, side ${side}`;
                body.manual.pos.copy(e);frame(1);
                input.lookAt(hipAt);frame(1);key('KeyE');
                check(input.layer==='seat',`${tag}: E starts lying down: `+status());
                check(until(()=>input.seated&&body.rig.layers.act?.name==='躺下'),`${tag}: reaches the lying motion: `+status());
                frame(300);
                const head=body.byName.Head.getWorldPosition(new THREE.Vector3()), mid=body.byName.AllBody.getWorldPosition(new THREE.Vector3());
                const off=head.clone().sub(pillowAt);
                check(Math.hypot(off.x,off.z)*m<0.15&&Math.abs(off.y)*m<0.2,
                  `${tag}: the head rests on the pillow (off by ${mm(off.x)}, ${mm(off.z)}, ${mm(off.y)} m)`);
                check(inside(bed.bounds,head)&&inside(bed.bounds,mid),
                  `${tag}: head and body lie inside the bed (${[head,mid].map(v=>mm(v.x)+','+mm(v.z))} in ${bed.bounds.map(mm)})`);
                check(Math.abs(mid.y-hipAt.y)*m<0.15,`${tag}: the hips are on the mattress (${mm(mid.y-hipAt.y)} m)`);
                // lying along the bed: the body's middle and head on the bed's long line, the head toward the pillow
                const lie=Math.atan2(head.x-mid.x,head.z-mid.z), turn=Math.atan2(Math.sin(lie-along),Math.cos(lie-along));
                check(Math.abs(turn)<0.35,`${tag}: lies along the bed, head to the pillow (${turn.toFixed(2)} rad off)`);
                key('Escape');
                check(until(()=>input.layer==='none')&&!node.userData.by,`${tag}: Esc gets up: `+status());
                check(W.standAt(body.manual.pos.x,body.manual.pos.z,N.radius).ok,`${tag}: gets up somewhere free`);
                check(exits.some(x=>x.distanceTo(body.manual.pos)<0.2),`${tag}: gets up at one of the bed's own sides`);
                frame(30);
                turns.add(rot); sides[side]=true;
              }
            }
          }
          check(turns.size===4,'every quarter turn was lain on somewhere: '+[...turns]);
          check(sides[0]&&sides[1],'both sides of a bed were used to lie down');
          check(!errors.length,'no page errors: '+errors.join(';'));
          document.body.textContent='YARD_BED_TURN_OK';
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''


class YardBedTurnTests(unittest.TestCase):
    def test_turned_beds_still_lie_true(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行床的转向检查')
        yard_page.YardFirstPersonTests.run_page(self, edge, TURN, 'YARD_BED_TURN_OK',
                                               layout={'items': []}, timeout=400)


if __name__ == '__main__':
    unittest.main()
