"""院子"看得见、听得见"的检查（yard_sense.test.js）放在真页面里跑：通用的、页面里的家具、1、3 号房朝走廊的透明窗和窗帘。布局用隔离副本。"""
import re
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page


class YardSensePageTests(unittest.TestCase):
    def test_sense_checks_pass_on_the_real_page(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行院子感知检查')
        script = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const T = await import('./yard_sense.test.js'), { WORLD } = await import('./yard_world.js');
          const check=(ok,name)=>{if(!ok)throw Error(name);};
          const plain = T.runYardSenseChecks(WORLD), page = await T.runYardSensePageChecks(), win = await T.runYardSenseFrontWindowChecks();
          // the picture agrees with the sense: each front window has a see-through pane over it (the glass lets rays
          // through, so it is looked up, not hit), and straight in from the gallery at eye height nothing solid stands in
          // the wall (an opaque window would)
          const H = WORLD.house, m = WORLD.metersPerUnit, meshes = []; let glass = null;
          __world.group.traverse(o => { if (o.isMesh && o.visible) meshes.push(o); });
          __world.group.traverse(o => { if (o.name === 'yard:glass') glass = o.children[0]; });
          check(glass && glass.material.transparent && glass.material.opacity < 0.6, 'the clear glass is there and see-through');
          const gp = glass.geometry.attributes.position.array, ray = new THREE.Raycaster();
          for (const xm of H.frontWins) {
            const x = xm/m + 0.2/m, y = H.floor + 1.3/m;
            let covered = false;
            for (let i = 0; i < gp.length; i += 12) {   // (one quad per pane, four corners)
              const xs = [gp[i], gp[i+3], gp[i+6], gp[i+9]], ys = [gp[i+1], gp[i+4], gp[i+7], gp[i+10]], zs = [gp[i+2], gp[i+5], gp[i+8], gp[i+11]];
              if (Math.max(...zs) - Math.min(...zs) < 0.01 && Math.abs(zs[0] - (H.z1 - H.wall/2)) < H.wall
                && x > Math.min(...xs) && x < Math.max(...xs) && y > Math.min(...ys) && y < Math.max(...ys)) covered = true;
            }
            check(covered, `window at ${xm} m has a clear pane over it`);
            ray.set(new THREE.Vector3(x, y, H.z1 + 1.0/m), new THREE.Vector3(0, 0, -1)); ray.far = 1.0/m + H.wall + 0.05/m;
            const hit = ray.intersectObjects(meshes, false)[0];
            check(!hit, `window at ${xm} m: something solid in the wall at z=${hit && hit.point.z.toFixed(1)} (wall ${(H.z1-H.wall).toFixed(1)}..${H.z1.toFixed(1)})`);
          }
          check(!errors.length,'页面没有报错：'+errors.join(';'));
          document.body.textContent=`YARD_SENSE_OK ${plain.length}/${page.length}/${win.length}`;
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        out = yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_SENSE_OK', layout={'items': []})
        print(re.search(r'YARD_SENSE_OK[^<]*', out).group(0))


if __name__ == '__main__':
    unittest.main()
