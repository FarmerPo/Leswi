// Focused common-contact regressions; no room rehearsal or saved layout is needed.
import * as THREE from './three/three.module.js';
import { softFurnitureBoxes, furnitureContains, furnitureDirection, springFurniture,
  SOFT_GPU_DECLARATIONS, SOFT_GPU_PUSH, SOFT_GPU_BOXES } from './soft_obstacles.js';

export function runSoftContactTests(preview, m) {
  let checks=0;
  const check=(ok,why)=>{checks++;if(!ok)throw Error(why);};
  const V=THREE.Vector3, origin={x:0,z:0};
  const make=(kind,at=origin)=>softFurnitureBoxes([{kind,id:kind,at}],1);
  const desk=make('desk'), chair=make('chair'), bed=make('bed');
  check(desk.length===5,'desktop and four legs, not an occupied-space envelope');
  check(chair.length===6 && chair.some(b=>b.seat),'occupied chair retains its physical seat');
  check(bed.length===8 && bed.some(b=>b.seat),'bed has mattress, boards, pillow and feet');
  for (const p of [new V(0,0.4,0),new V(0,0.1,0.15),new V(0,0.65,0)])
    check(!desk.some(b=>furnitureContains(b,p)),'desk knee/under-top void is not solid');
  check(furnitureContains(desk[0],new V(0,0.73,0)),'desktop remains solid');
  check(desk.slice(1).every(b=>furnitureContains(b,b.c)),'all four legs remain solid');
  check(!chair.some(b=>furnitureContains(b,new V(0,0.2,0))),'chair leg gap remains open');
  check(!chair.some(b=>furnitureContains(b,new V(0,0.6,0))),'seated body space is not the backrest');
  const actor={wrap:new THREE.Group(),clothFree:1};
  check(furnitureDirection(actor,desk[0],new V(0,0.739,0)).y>0.99,'top contact goes up');
  check(furnitureDirection(actor,desk[0],new V(0,0.691,0)).y< -0.99,'underside contact may go down');
  check(furnitureDirection(actor,desk[0],new V(-0.599,0.715,0)).x< -0.99,'current left contact goes left');
  check(furnitureDirection(actor,desk[0],new V(0.599,0.715,0)).x>0.99,'same actor and box change contact side next step');
  check(furnitureDirection(actor,chair[0],new V(0,0.429,0)).y>0.99,'seated cloth is supported by the seat');
  check(furnitureDirection(actor,chair[0],new V(0,0.381,0)).y< -0.99,'seat underside does not pull cloth through the seat');
  const rotation=0.73, at={x:3,y:0.7,z:-4,rotation}, rotated=make('desk',at);
  const matrix=new THREE.Matrix4().makeRotationY(rotation).setPosition(3,0.7,-4);
  for (let i=0;i<desk.length;i++) {
    const p=desk[i].c.clone().applyMatrix4(matrix);
    check(furnitureContains(rotated[i],p),'rotated component contains the same local point');
  }
  const leg=rotated[1], nearFloor=leg.c.clone().addScaledVector(leg.axes[1],-leg.half[1]+0.0001);
  check(furnitureDirection(actor,leg,nearFloor).dot(leg.axes[1])>=0,'raised-floor furniture does not choose an escape through its floor');
  let ghost;
  const b=rotated[0];
  for (let x=1;x<10 && !ghost;x++) for(let z=1;z<10 && !ghost;z++) {
    const p=new V(b.min.x+(b.max.x-b.min.x)*x/10,b.c.y,b.min.z+(b.max.z-b.min.z)*z/10);
    if(!furnitureContains(b,p))ghost=p;
  }
  check(!!ghost,'rotated AABB has a real empty corner');
  const head=ghost.clone().add(new V(0,1,0)), next=ghost.clone();
  actor.furnitureBoxes=[b];
  const j={len:1,prev:next.clone()};
  check(!springFurniture(actor,j,next,head,1,1/60,1) && next.equals(ghost),'CPU does not collide with a rotated AABB ghost');
  const p=preview.bodies.find(body=>body.person.tail.length>2).person;
  const tb=p.tail[1], tailHead=tb.b.getWorldPosition(new V());
  const endpoint=tailHead.clone().addScaledVector(tb.dir,tb.len);
  const half=0.12/m, center=endpoint.clone().add(new V(-half*0.6,0,0));
  const tailBox={name:'tail-contact',c:center,half:[half,half,half],axes:[new V(1,0,0),new V(0,1,0),new V(0,0,1)],
    rotation:new THREE.Quaternion(),min:center.clone().addScalar(-half),max:center.clone().addScalar(half)};
  const joints=p.joints, oldBoxes=p.furnitureBoxes, positions=p.tail.map(t=>t.b.position.clone());
  try {
    p.joints=[]; p.furnitureBoxes=[tailBox];
    preview.softSim.step(p,1/60,2,false);
    check(p.softReport.pushStepMetres>0,'real authored tail calls the common furniture entry with springs disabled');
    check(p.softReport.pushStepMetres<=0.02+1e-9 && p.softReport.pushTurnDegrees<=2+1e-9,'tail uses the common display-frame budget');
    check(p.tail.every((t,i)=>t.b.position.equals(positions[i]) && t.dir.toArray().every(Number.isFinite)),'tail contact retains anchors, lengths and finite directions');
    const u=p.mesh.material.userData.capU;
    check(u.uSoftCount.value===1 && u.uSoftCenter.value[0].equals(tailBox.c),'actual shared renderer receives component transforms');
  } finally {p.joints=joints;p.furnitureBoxes=oldBoxes;}
  // Wings keep their own-body avoidance but take no furniture (user, 11-17: pushed wings pull the back of the clothes).
  const winged=preview.bodies.map(body=>body.person).find(q=>q.joints.some(j=>/_Wing_/.test(j.b.name)));
  check(!!winged,'a real body with authored wings is present');
  const wj=winged.joints.find(j=>/_Wing_/.test(j.b.name)), wc=wj.cur.clone(), wh=0.3/m;
  const wingBox={name:'wing-contact',c:wc,half:[wh,wh,wh],axes:[new V(1,0,0),new V(0,1,0),new V(0,0,1)],
    rotation:new THREE.Quaternion(),min:wc.clone().addScalar(-wh),max:wc.clone().addScalar(wh)};
  const wJoints=winged.joints, wBoxes=winged.furnitureBoxes, wTail=winged.tail;
  try {
    winged.joints=[wj]; winged.furnitureBoxes=[wingBox]; winged.tail=[];
    preview.softSim.step(winged,1/60,3,false);
    check(winged.softReport.pushStepMetres===0,'wing bones are not pushed by furniture');
    const sh={uniforms:{},vertexShader:'#include <common>\n#include <skinning_vertex>'};
    winged.mesh.material.onBeforeCompile(sh);
    const gate=sh.vertexShader.indexOf('if (clothFlag < 1.5) {'), push=sh.vertexShader.indexOf('uSoftWorld * vec4');
    check(gate>=0 && push>gate,'GPU furniture push skips wing vertices');
  } finally {winged.joints=wJoints;winged.furnitureBoxes=wBoxes;winged.tail=wTail;}
  checkGpuContacts(check,desk,rotated,m);
  return checks;
}

function checkGpuContacts(check, desk, rotated, m) {
  const renderer=new THREE.WebGLRenderer(), target=new THREE.WebGLRenderTarget(1,1), scene=new THREE.Scene();
  const camera=new THREE.Camera(), errors=[];
  renderer.debug.onShaderError=()=>errors.push('contact shader compilation failed');
  const vectors=()=>Array.from({length:SOFT_GPU_BOXES},()=>new THREE.Vector3());
  const u={uSoftWorld:{value:new THREE.Matrix4()},uSoftLocal:{value:new THREE.Matrix4()},uSoftMin:{value:vectors()},uSoftMax:{value:vectors()},
    uSoftCenter:{value:vectors()},uSoftDir:{value:vectors()},uSoftRotation:{value:Array.from({length:SOFT_GPU_BOXES},()=>new THREE.Vector4(0,0,0,1))},
    uSoftCount:{value:1},uSoftFloor:{value:-10},uSoftPushLimit:{value:0.005}};
  const material=new THREE.ShaderMaterial({uniforms:u,depthTest:false,depthWrite:false,
    vertexShader:SOFT_GPU_DECLARATIONS+'\nvarying vec3 delta;void main(){vec3 transformed=position;'+SOFT_GPU_PUSH+'\ndelta=transformed-position;gl_Position=vec4(0.0,0.0,0.0,1.0);gl_PointSize=1.0;}',
    fragmentShader:'varying vec3 delta;void main(){gl_FragColor=vec4(vec3(0.5)+delta*80.0,1.0);}'});
  const geometry=new THREE.BufferGeometry();geometry.setAttribute('position',new THREE.Float32BufferAttribute([0,0,0],3));
  const point=new THREE.Points(geometry,material);point.frustumCulled=false;scene.add(point);
  const pixel=new Uint8Array(4);
  const probe=(box,p)=>{
    u.uSoftMin.value[0].set(...box.half.map(n=>-n));u.uSoftMax.value[0].set(...box.half);
    u.uSoftCenter.value[0].copy(box.c);u.uSoftRotation.value[0].set(box.rotation.x,box.rotation.y,box.rotation.z,box.rotation.w);
    // Deliberately stale bias: actual vertex contact must override it.
    u.uSoftDir.value[0].set(1,0,0);
    geometry.attributes.position.setXYZ(0,...p.toArray());geometry.attributes.position.needsUpdate=true;
    renderer.setRenderTarget(target);renderer.render(scene,camera);renderer.readRenderTargetPixels(target,0,0,1,1,pixel);
    return new THREE.Vector3(...pixel.slice(0,3)).divideScalar(255).addScalar(-0.5).divideScalar(80);
  };
  try {
    const top=probe(desk[0],new THREE.Vector3(0,0.73,0));
    check(top.y>0.003 && Math.abs(top.x)<0.0001,'GPU chooses actual top contact despite a stale horizontal bias');
    const bottom=probe(desk[0],new THREE.Vector3(0,0.70,0));
    check(bottom.y< -0.003,'GPU preserves the desktop underside');
    const local=new THREE.Vector3(-0.59,0.715,0), matrix=new THREE.Matrix4().makeRotationY(0.73).setPosition(3,0.7,-4);
    const side=probe(rotated[0],local.applyMatrix4(matrix));
    check(side.dot(rotated[0].axes[0])< -0.003,'GPU rotates the component contact normal back to world space');
    check(!errors.length,errors.join(';'));
  } finally {renderer.setRenderTarget(null);geometry.dispose();material.dispose();target.dispose();renderer.dispose();}
}
