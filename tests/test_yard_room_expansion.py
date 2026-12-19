"""Northward extension, legacy world poses and warm reopening, with disposable data only."""
import json
import pathlib
import tempfile
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


READY = r'''
import * as THREE from 'three';
for (let i=0;i<1200&&!window.__ready;i++) await new Promise(r=>setTimeout(r,50));
if (!window.__ready) throw Error('page not ready');
const W=__world, P=W.props, H=__YARD.house, m=__YARD.metersPerUnit, N=__yardNav;
const check=(ok,name)=>{if(!ok)throw Error(name);};
const at=(x,z)=>new THREE.Vector3(x/m,H.floor,z/m);
'''


class YardRoomExpansionTests(unittest.TestCase):
    def test_extended_rooms_routes_and_legacy_layout_survive_warm_reopen(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法检查扩房与旧布局恢复')
        first = READY + r'''
try {
  const near=(a,b)=>Math.abs(a-b)<1e-6;
  const {roomFrame}=await import('./yard_rooms.js');
  const {placeAt,placeNamed,placePoint}=await import('./yard_places.js');
  const {photoFrames}=await import('./yard_world.js');
  const {encodeCache,decodeCache}=await import('./yard_cache.js');
  const bytes=new Uint32Array([10,20,30]), packed=await encodeCache({a:bytes.subarray(0,2),
    b:new Uint32Array(bytes.buffer,0,2), tail:bytes.subarray(1)}), decoded=await decodeCache(packed);
  check(decoded.a.buffer===decoded.b.buffer&&decoded.tail[0]===20&&decoded.tail[1]===30,'shared bytes deduplicated without losing subarrays');
  check((await encodeCache(decoded)).byteLength===packed.byteLength,'cache does not grow on roundtrip');
  const {makeDynamicLights}=await import('./yard_lighting.js');
  const scene=new THREE.Scene(), base=new THREE.MeshBasicMaterial(), geometry=new THREE.BoxGeometry(1,1,1);
  base.userData.timeBlend={value:0};base.userData.windTime={value:0};
  const probe=new THREE.Mesh(geometry,base);scene.add(probe);
  const lamps=makeDynamicLights(scene,[probe],base);lamps.add('probe');scene.onBeforeRender();
  check(probe.material!==base&&probe.material.userData.timeBlend===base.userData.timeBlend&&
    probe.material.userData.windTime===base.userData.windTime,'lit material exposes the live shader uniforms');
  geometry.dispose();probe.material.dispose();base.dispose();
  check(near(H.z0*m,-10.5)&&near(H.z1*m,-4.1),'only the north wall moves');
  check(near(__YARD.ground.notch.z0,H.z0)&&__YARD.ground.z0*m<=-11.25,'hill follows north wall');
  check(near(__YARD.fence.back,H.z0),'north fence follows wall');
  check(N.nodes.every(n=>Math.abs((__YARD.fence.front-n.pos.z)/(0.2/m)-Math.round((__YARD.fence.front-n.pos.z)/(0.2/m)))<1e-6),
    'navigation rows stay anchored to the unchanged south boundary');
  check(near(H.gallery.z0*m,-4.1)&&near(H.gallery.z1*m,-2.1),'front gallery stays');
  check(near(H.living.z0*m,-2.1)&&near(H.living.z1*m,4.6),'living room stays');
  check(near(__YARD.fence.front*m,7.5),'front gate stays');
  check(near(H.floors[0][1],H.z0),'north and west floors extend');
  check(placeAt(-13.8,-10)?.name==='画廊','extended west gallery named');
  check(placePoint(placeNamed('画廊')).join()===String([-13.8,0.25]),'gallery destination stays');
  check(placeAt(4.8,-10.2)?.name==='后门','back gate bounds move');
  check(Math.abs(photoFrames(__YARD)[0].z*m+10.3)<0.1,'photo stays on new north wall');
  const gate=placePoint(placeNamed('后门'));
  check(N.route(at(0,2),at(...gate)).length,'lawn to moved back gate');
  for(let i=0;i<4;i++) {
    const f=roomFrame(__YARD,i), x=H.backDoors[i]*m, front=H.doors[i]*m;
    check(near(f.width,4)&&near(f.depth,6),'clear room size '+i);
    const balcony=at(x,-11.2), point=at(front,-3.5);
    check(W.standAt(balcony.x,balcony.z,N.radius).ok,'balcony floor '+i);
    check(N.route(point,balcony).length,'front door to balcony '+i);
    check(!W.standAt(balcony.x,(-12.05)/m,N.radius).ok,'cannot walk past balcony rail '+i);
    const legacy=P.initial.items.filter(r=>new RegExp(`^room-${i+1}-(bed|chair|lamp|extra-)`).test(r.id));
    check(legacy.length>=3,'room furniture present '+i);
  }
  // The below-ground faces must exist: negative run tops used to be mistaken for a skip marker.
  const ray=new THREE.Raycaster(), meshes=W.group.children.filter(p=>p.isMesh);
  for(const x of H.backDoors) for(const y of [-0.1,-0.4,-0.8]) {
    ray.set(new THREE.Vector3(x,y/m,-13/m),new THREE.Vector3(0,0,1));ray.far=3/m;
    const hit=ray.intersectObjects(meshes,false)[0];
    check(hit&&Math.abs(hit.point.z-H.z0)*m<0.6,'visible slope behind balcony '+x+' '+y);
  }
  check(near(P.items.find(p=>p.id==='room-1-out-1').object.position.z*m,-3.6),'outside step stays in gallery');
  const {ROOMS}=await import('./yard_rooms.js');
  check(!P.items.some(p=>/^room-1-extra-/.test(p.id))&&ROOMS[0].phase2.pieces.some(p=>p.kind==='plant'),
    'new room-1 decor stays in phase two, not on top of a legacy saved bed');
  // Frozen pre-extension world poses (metres), not today's defaults shifted south.
  // Source: the 0.1.115 room recipes/defaults, with the original test's 1.5 m shift
  // and its main chairs moved north 0.1 m / turned 90 degrees. Recipe rotations
  // are baked into the cells: these rotations are the saved Group transforms.
  const oldRoomPoses={
    'room-1-bed':[-9.45,-6.8,0], 'room-1-chair':[-11.8,-6.3,90], 'room-1-lamp':[-10.43,-7.5,0],
    'room-2-bed':[-5.25,-6.8,0], 'room-2-chair':[-7.65,-7.05,90], 'room-2-lamp':[-7.05,-7.7,0],
    'room-3-bed':[-3.35,-6.8,0], 'room-3-chair':[-1,-6.1,90], 'room-3-lamp':[-2.37,-7.5,0],
    'room-3-extra-1':[-1,-7.5,0],
    'room-4-bed':[3.15,-6.8,0], 'room-4-chair':[0.72,-6.75,90], 'room-4-lamp':[2.17,-7.5,0],
    'room-4-extra-1':[0.6,-5.1,0],
  };
  const legacy=P.snapshot(), shift=1.5/m;
  // A new desk has no row in a pre-extension save. Never manufacture one from its new default.
  const roomMovable=id=>/^room-\d+-(bed|chair|lamp|desk|extra-)/.test(id);
  legacy.items=legacy.items.filter(row=>!roomMovable(row.id)||Object.hasOwn(oldRoomPoses,row.id));
  for(const [id,[x,z,rotation]] of Object.entries(oldRoomPoses)) {
    const row=legacy.items.find(row=>row.id===id);
    check(!!row,'historical furniture still supported '+id);
    Object.assign(row,{position:[x/m,H.floor,z/m],rotation});
  }
  check(legacy.items.filter(row=>roomMovable(row.id)).length===14,'all 14 frozen historical room poses present');
  check(Object.entries(oldRoomPoses).some(([id,[x,z,rotation]])=>{
    const row=P.initial.items.find(row=>row.id===id);
    return !near(row.position[0]*m,x)||!near(row.position[2]*m,z)||row.rotation!==rotation;
  }),'legacy fixture differs from current defaults');
  for(const row of legacy.items) {
    if (row.id==='reading-cabinet'||/^room-\d+-(back|north)/.test(row.id)) row.position[2]+=shift;
  }
  legacy.fixtures.find(f=>f.id==='room-2-back').open=false;
  legacy.fixtures.find(f=>f.id==='room-3-north-west').open=false;
  Object.assign(legacy.fixtures.find(f=>f.id==='room-4-lamp'),{enabled:false,brightness:0.4});
  check(await P.load(legacy),'legacy load');
  check(P.returned.length===0,'no legacy furniture reset: '+P.returned);
  const actual=P.snapshot();
  for(const row of legacy.items.filter(r=>!P.items.find(p=>p.id===r.id).fixed)) {
    const got=actual.items.find(r=>r.id===row.id);
    check(got.rotation===row.rotation&&got.position.every((v,i)=>near(v,row.position[i])),'legacy pose '+row.id);
  }
  check(JSON.stringify(actual.fixtures)===JSON.stringify(legacy.fixtures),'all fixture states survive');
  check(await fetch('/api/yard/layout',{method:'POST',body:JSON.stringify(legacy)}).then(r=>r.ok),'save legacy fixture');
  await W.relight('dusk');await N.ready;await W.prepareTimes();await W.flushCache();
  document.body.textContent='EXPANDED_LEGACY_OK '+JSON.stringify(legacy);
} catch(e) {document.body.textContent='FAILED: '+e.stack;}
'''
        # A private cache proves the updated layout was actually saved, rather than finding another group's cache.
        with tempfile.TemporaryDirectory(prefix='leswi-expansion-cache-', ignore_cleanup_errors=True) as folder:
            cache = pathlib.Path(folder)
            dom = yard_page.YardFirstPersonTests.run_page(
                self, edge, first, 'EXPANDED_LEGACY_OK ', layout={'items': []}, cache=cache, timeout=180)
            saved = json.loads(dom.removeprefix('EXPANDED_LEGACY_OK '))
            second = READY + r'''
try {
  check(W.info.cacheHit&&W.info.compute.tiles===0,'legacy layout reopened from complete cache');
  const saved=await fetch('/api/yard/layout').then(r=>r.json());
  const current=P.snapshot();
  check(P.returned.length===0,'reopening resets no furniture');
  for(const row of saved.items.filter(r=>!P.items.find(p=>p.id===r.id).fixed)) {
    const got=current.items.find(r=>r.id===row.id);
    check(got.rotation===row.rotation&&got.position.every((v,i)=>Math.abs(v-row.position[i])<1e-6),'warm pose '+row.id);
  }
  check(JSON.stringify(current.fixtures)===JSON.stringify(saved.fixtures),'warm fixture states');
  check(!W.standAt(H.backDoors[1],H.z0+H.wall+0.03/m,N.radius).ok,'saved closed balcony blocks');
  document.body.textContent='EXPANDED_WARM_OK';
} catch(e) {document.body.textContent='FAILED: '+e.stack;}
'''
            yard_page.YardFirstPersonTests.run_page(
                self, edge, second, 'EXPANDED_WARM_OK', layout=saved, cache=cache)
