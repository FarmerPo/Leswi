"""房间露台的地板不该一格亮一格暗；房里吊灯的吊杆要接到吊顶上。真实页面里验，布局用隔离副本。"""
import re
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class YardBalconyLightTests(unittest.TestCase):
    def test_balcony_boards_are_lit_evenly_and_lantern_rods_reach_the_ceiling(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行露台光照检查')
        script = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const W=__world,H=__YARD.house,m=__YARD.metersPerUnit,B=H.balcony,F0=H.floor;
          const check=(ok,name)=>{if(!ok)throw Error(name);};
          const meshes=[]; W.group.traverse(o=>{ if(o.isMesh) meshes.push(o); });
          // 1. 每间房露台地板朝上的面：烘好的亮度（顶点色 / 底色）在黄昏里应当一样，不该一格亮一格暗
          const report=[];
          for (const [n,[r0,r1]] of H.rooms.entries()) {
            const x0=r0+B.inset+4, x1=r1-B.inset-4, z0=H.z0-B.depth+5, z1=H.z0-4, light=[];
            for (const mesh of meshes) { const g=mesh.geometry, a=g.attributes, nr=a.normal, al=a.yardAlbedo, tc=g.userData.timeColors;
              if (!nr||!al||!tc||!tc.dusk) continue; const p=a.position.array, c=tc.dusk.array;
              for (let v=0; v<a.position.count; v++) {
                if (nr.array[v*3+1]<0.99) continue;
                const x=p[v*3], y=p[v*3+1], z=p[v*3+2];
                if (Math.abs(y-F0)>0.01||x<x0||x>x1||z<z0||z>z1) continue;
                if (al.array[v*3+1]>0.02) light.push(c[v*3+1]/al.array[v*3+1]); } }
            check(light.length>100, `room-${n+1} 的露台地板取到了面：${light.length}`);
            const sorted=light.slice().sort((p,q)=>p-q), mid=sorted[sorted.length>>1];
            const odd=light.filter(v=>v<mid*0.8||v>mid*1.25).length/light.length;
            report.push(`room-${n+1} ${(odd*100).toFixed(1)}%`);
            check(odd<0.03, `room-${n+1} 露台地板一格亮一格暗：${(odd*100).toFixed(1)}% 的格子和别的差一截`);
          }
          // 2. 房里和公共角的吊灯：从灯顶往上到吊顶，每一段高度都有东西（吊杆或底座），不悬空
          const ray=new THREE.Raycaster(), up=new THREE.Vector3(0,1,0), left=new THREE.Vector3(-1,0,0);
          const lampY=F0+2.05/m, z=(H.z0+H.z1)/2;
          for (const x of [...H.rooms.map(([a,b])=>(a+b)/2), (H.x0+H.rooms[0][0])/2]) {
            ray.set(new THREE.Vector3(x+2.5,lampY+5,z),up); ray.far=60;
            const ceil=ray.intersectObjects(meshes,false)[0];
            check(ceil&&ceil.point.y>lampY+5, `x=${x.toFixed(1)} 灯上面有吊顶`);
            const gaps=[];
            for (let y=lampY+4.2; y<ceil.point.y-0.2; y+=0.5) {
              ray.set(new THREE.Vector3(x+2.2,y,z),left); ray.far=4.4;
              const hit=ray.intersectObjects(meshes,false)[0];
              if (!hit||Math.abs(hit.point.x-x)>1.7) gaps.push(((ceil.point.y-y)*m*100).toFixed(0)+'cm');
            }
            check(!gaps.length, `x=${x.toFixed(1)} 的吊杆没接到吊顶，离吊顶这些高度是空的：${gaps.join(',')}`);
          }
          check(!errors.length,'页面没有报错：'+errors.join(';'));
          document.body.textContent='YARD_BALCONY_OK '+report.join(' | ');
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_BALCONY_OK', layout={'items': []})
        print(re.search(r'YARD_BALCONY_OK[^<]*', out).group(0))


if __name__ == '__main__':
    unittest.main()
