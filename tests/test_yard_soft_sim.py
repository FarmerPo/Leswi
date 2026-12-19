"""The isolated preview builds and advances the actual yard soft bodies."""
import pathlib
import shutil
import unittest
from unittest import mock

from memorynet.paths import find_edge
from tests import test_yard_first_person as yard_page


class YardSoftSimTests(unittest.TestCase):
    def test_preview_uses_live_skeleton_springs_and_shader(self):
        edge = find_edge()
        if not edge:
            self.fail('没有 Edge，无法检查共用软部件模拟')
        copytree = shutil.copytree

        def instrument(src, dst, *args, **kwargs):
            result = copytree(src, dst, *args, **kwargs)
            if pathlib.Path(src) == yard_page.YARD:
                path = pathlib.Path(dst) / 'furniture_preview.html'
                page = path.read_text(encoding='utf-8')
                # The compact preview omits optional head/body tags; add them only to this test copy.
                page = page.replace('<meta ', '<head><meta ', 1).replace('<aside>', '</head><body><aside>', 1)
                path.write_text(page.replace('</html>', '</body></html>'), encoding='utf-8')
            return result

        script = r'''
        import { play, update } from './motion.js';
        import { MOTIONS, DESK_TYPING } from './motions_lib.js';
        import { bindPreviewDesk } from './furniture_rehearsal.js';
        import { softFurnitureBoxes, nearbyFurniture } from './soft_obstacles.js';
        import { WORLD } from './yard_world.js';
        const errors=[];
        addEventListener('error', e=>errors.push(e.message));
        addEventListener('unhandledrejection', e=>errors.push(String(e.reason)));
        try {
          while (!document.body.dataset.furnitureReady && !errors.length)
            await new Promise(resolve=>setTimeout(resolve,20));
          if(document.body.dataset.furnitureReady!=='true') throw Error(document.querySelector('#result').textContent+errors.join(';'));
          const preview=window.__furniturePreview, m=WORLD.metersPerUnit;
          let checks=0; const check=(ok,why)=>{checks++;if(!ok)throw Error(why);};
          check(preview.bodies.length===4,'four actual bodies load');
          check(preview.bodies.some(b=>b.person.tail.length>0),'tail chains load where present in the model');
          const desk=preview.preview.items.find(p=>p.kind==='desk');
          const boxes=softFurnitureBoxes(preview.preview.items,m);
          const lib={...MOTIONS,桌前打字:DESK_TYPING};
          for(const body of preview.bodies) {
            const p=body.person;
            check(body.softSim===preview.softSim && p.mesh.isSkinnedMesh,'preview shares the yard builder and simulation');
            check(p.joints.length>0 && p.gpuCaps.length>0,'real springs and GPU capsules exist');
            check(body.parts.every(part=>p.mesh.skeleton.bones.includes(part.bone)),'checker reads the rendered skeleton');
            bindPreviewDesk(body,desk.at,preview.preview.items);
            const local=p.joints.map(j=>j.b.position.clone()), lengths=p.joints.map(j=>j.len);
            play(body.rig,'桌前打字',lib,0);
            let currents;
            for(let frame=0;frame<60;frame++) {
              const seconds=frame/60;
              p.words=update(body.rig,seconds,lib)||{};
              p.furnitureBoxes=nearbyFurniture(p,boxes,m);
              preview.softSim.step(p,frame?1/60:0,seconds,frame===0);
              if(frame===0) currents=p.joints.map(j=>j.cur.clone());
            }
            check(p.joints.some((j,i)=>j.cur.distanceTo(currents[i])>0.01),'real spring state advances');
            check(p.joints.every((j,i)=>j.len===lengths[i] && j.b.position.equals(local[i])),'attachments and segment lengths stay fixed');
            check(p.joints.every(j=>j.cur.toArray().every(Number.isFinite)),'spring state remains finite');
            check(p.softReport && p.mesh.material.userData.capU.uCapR.value.some(r=>r>0),'shared diagnostics and shader uniforms update');
          }
          const {runSoftContactTests}=await import('./soft_contacts.test.js');
          const contacts=runSoftContactTests(preview,m);
          check(contacts>=30,'component, tail and real GPU contact regressions execute');
          const {runSoftVerdictTests}=await import('./soft_verdict.test.js');
          check(runSoftVerdictTests()===14,'the 10% deep-penetration, fling and shaking rules each fail on their own');
          check(!errors.length,errors.join(';'));
          document.body.textContent='YARD_SHARED_SOFT_OK '+checks;
        } catch(e) { document.body.textContent='FAILED: '+e.stack; }
        '''
        with mock.patch.object(yard_page.shutil, 'copytree', instrument):
            result = yard_page.YardFirstPersonTests.run_page(
                self, edge, script, 'YARD_SHARED_SOFT_OK ', yard=False,
                page_name='furniture_preview.html', timeout=90)
        self.assertEqual(result, 'YARD_SHARED_SOFT_OK 33')


if __name__ == '__main__':
    unittest.main()
