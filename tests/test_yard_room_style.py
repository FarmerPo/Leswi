"""每间房的内墙、床品和窗帘各归各的：真实页面里验，布局用隔离副本。"""
import json
import pathlib
import re
import unittest

from memorynet.web import find_edge
from tests import test_yard_first_person as yard_page

ROOMS = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/yard/rooms'


def room_text(n):
    return (ROOMS / f'room-{n}.js').read_text(encoding='utf-8')


def room_wall(n, key='wall'):
    """A room's own colour, read from the file its owner edits -- never written down here."""
    found = re.search(key + r":\s*'(#[0-9a-fA-F]{6})'", room_text(n))
    if not found:
        raise AssertionError(f'room-{n}.js 里没写 {key}')
    return found.group(1).lower()


def room_owner(n):
    found = re.search(r"owner:\s*'(\w+)'", room_text(n))
    if not found:
        raise AssertionError(f'room-{n}.js 里没写 owner')
    return found.group(1)


def room_pieces(n, key='pieces'):
    """How many extra pieces that file asks for (an empty list is none)."""
    body = re.search(key + r':\s*\[(.*?)\]', room_text(n), re.S)
    return 0 if not body else body.group(1).count('kind:')


class YardRoomStyleTests(unittest.TestCase):
    def test_each_room_paints_its_own_walls_and_keeps_its_own_furniture(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行房间配色检查')
        script = r'''
        import * as THREE from 'three';
        import ROOMS from './rooms/index.js';
        import { furnitureStyle } from './furniture_styles.js';
        import { FURNITURE_SPEC, furnitureKind } from './furniture_spec.js';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const W=__world,P=W.props,H=__YARD.house,m=__YARD.metersPerUnit;
          const check=(ok,name)=>{if(!ok)throw Error(name);};
          const frame=n=>__bench(n,undefined,undefined,false);
          // 0. 期望值就从各人自己的文件里取 —— 谁换了自己房间的颜色，这项不该跟着红
          const R1=ROOMS[0], R4=ROOMS[3];
          check(/^#[\da-f]{6}$/i.test(R1.wall)&&/^#[\da-f]{6}$/i.test(R4.accent),'四份房间文件都写了颜色');
          // 1. 房间文件是每间房的默认值（存档里没有时）
          const snap=P.snapshot(), r1=snap.rooms.find(r=>r.id==='room-1'), r4=snap.rooms.find(r=>r.id==='room-4');
          check(r1.owner==='claude'&&r4.owner==='deepseek','房间归属来自各自的文件');
          check(r1.wallColor===R1.wall&&r1.accentColor===R1.accent,'room-1 用自己文件里的默认色：'+JSON.stringify(r1));
          check(r4.wallColor===R4.wall&&r4.accentColor===R4.accent,'room-4 用自己文件里的色：'+JSON.stringify(r4));
          // Custom draw(kind) replaces the neutral liner; only fallback surfaces carry runtime paint codes.
          const expectedCodes = [];
          for (const [i,room] of ROOMS.entries()) for (const [kind,offset] of [['wall',0],['baseboard',4]]) {
            let boxes=0; const spec=furnitureKind(kind), context={width:4,depth:6,side:'north'};
            const result=furnitureStyle(room.style||room.owner).draw(kind, {box:()=>boxes++,
              colors:new Proxy({}, {get:()=>1}), context, style:{},
              spec:{...FURNITURE_SPEC,[kind]:spec,surface:{...context,height:spec.envelope[4],envelope:spec.envelope}}});
            check(result===false ? boxes===0 : boxes>0, 'draw('+kind+') explicitly owns or declines room-'+(i+1));
            if(result===false) expectedCodes.push(i+1+offset);
          }
          // 2. Room codes belong only to fallback walls/baseboards, not owner-drawn material colours.
          const marked=[], codes=new Set();
          W.group.traverse(o=>{ if(!o.isMesh) return; const a=o.geometry.attributes.yardRoom; if(!a) return;
            const set=new Set(); for(const v of a.array) if(v) set.add(v);
            if(set.size){ marked.push(o); set.forEach(c=>codes.add(c)); } });
          check(marked.length>0,'内墙贴面带上了房号');
          check([...codes].sort((a,b)=>a-b).join()===expectedCodes.sort((a,b)=>a-b).join(),
            '墙和墙脚标记按 draw(kind) 是否接管：'+JSON.stringify({actual:[...codes],expected:expectedCodes}));
          // 3. 换色是运行时代进去的：改一间，别间一个顶点都不动
          const sample=code=>{ const out=[];
            for(const mesh of marked){ const a=mesh.geometry.attributes.yardRoom.array, c=mesh.geometry.userData.timeColors.dusk.array;
              for(let v=0;v<a.length;v++) if(a[v]===code) out.push(c[v*3],c[v*3+1],c[v*3+2]); if(out.length) return out; }
            return out; };
          const base1=sample(1).slice(), base2=sample(2).slice();
          check(base1.length>0&&base2.length>0,'两间房都能取到顶点色');
          check(Math.max(...base1)>0.35,'内墙有受光的面（不是全被挡住）');
          // 同一个颜色再设一次，墙色必须一点不变 —— 颜色只乘一遍（缓存里的几何已经上过色也不能再乘）
          check(await P.setRoom('room-1',{wallColor:R1.wall,accentColor:R1.accent}),'同色再设一次也存得下');
          await new Promise(r=>requestAnimationFrame(r)); frame(1);
          check(sample(1).every((v,i)=>Math.abs(v-base1[i])<0.01),'同一个颜色再设一次，墙色不变（没有乘两遍）');
          check(await P.setRoom('room-1',{wallColor:'#8a2b2b',accentColor:'#2b3b8a'}),'room-1 换色保存成功');
          await new Promise(r=>requestAnimationFrame(r)); frame(1);
          const after1=sample(1);
          // 逐顶点算改色前后的比值：墙上每个面（朝内、朝上、朝下）都乘的是同一个颜色
          const ratio=(before,after)=>[0,1,2].map(k=>{let s=0,n=0; for(let i=k;i<before.length;i+=3){ if(before[i]>0.02){ s+=after[i]/before[i]; n++; } } return s/n;});
          const red=ratio(base1,after1);
          check(red[0]>red[1]*1.5&&red[0]>red[2]*1.5,'room-1 内墙变红（倍数）：'+red.map(v=>v.toFixed(3)));
          check(sample(2).every((v,i)=>Math.abs(v-base2[i])<1e-6),'room-2 一个顶点都没动');
          // 4. 共享墙体、碰撞没被内衬碰过
          const wallX=H.rooms[1][0]-H.wall/2, midZ=(H.z0+H.wall+H.z1-H.wall)/2;
          check(!W.standAt(wallX,midZ,0.2/m).ok,'两间房之间的墙还挡人');
          const centre=W.standAt((H.rooms[1][0]+H.rooms[1][1])/2,midZ,0);
          check(centre.on==='house'&&Math.abs(centre.y-H.floor)<1e-6,'房间中间还是屋里的地面：'+JSON.stringify(centre));
          // 5. 每间房自己的位置和额外家具（写在 room-4 的 pieces 里；期望的位置也从那个文件取）
          const extra=P.items.find(p=>p.id==='room-4-extra-1'), want=(R4.pieces||[])[0];
          check(!!want,'room-4 文件里写了额外家具：'+JSON.stringify(R4.pieces));
          check(!!extra&&extra.seats.length===1,'room-4 文件里那把椅子摆进来了，也能坐');
          const at=extra.object.getWorldPosition(new THREE.Vector3());
          check(Math.abs((at.x-H.rooms[3][0])*m-want.x)<0.08&&Math.abs((at.z-(H.z0+H.wall))*m-want.z)<0.08,
            `椅子站在房间文件写的 (${want.x}, ${want.z}) 米处：`+[(at.x-H.rooms[3][0])*m,(at.z-(H.z0+H.wall))*m].map(v=>v.toFixed(2)));
          check(P.begin(extra.id),'额外家具能搬'); P.cancel();
          const bed=P.items.find(p=>p.id==='room-4-bed'), bp=bed.object.getWorldPosition(new THREE.Vector3());
          const bedX=(R4.bed||{}).x;
          check(bedX===undefined||Math.abs((bp.x-H.rooms[3][0])*m-bedX)<0.08,'床站在房间文件写的位置上');
          check(!errors.length,'页面没有报错：'+errors.join(';'));
          document.body.textContent='YARD_ROOM_STYLE_OK';
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_ROOM_STYLE_OK', layout={'items': []})

    def test_old_save_does_not_cover_the_room_file(self):
        """存档里留着房主换色以前的颜色（每次开关门都会把四间房的颜色一起存下）：墙还是按房间文件画，存档格式不动。"""
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行房间配色检查')
        stale = {'id': 'room-2', 'owner': room_owner(2), 'wallColor': '#123456', 'accentColor': '#654321'}
        if room_wall(2) == stale['wallColor']:
            stale['wallColor'] = '#214365'
        script = r'''
        import ROOMS from './rooms/index.js';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const W=__world,P=W.props,R2=ROOMS[1];
          const check=(ok,name)=>{if(!ok)throw Error(name);};
          const frame=n=>__bench(n,undefined,undefined,false);
          await P.ready; await new Promise(r=>requestAnimationFrame(r)); frame(1);
          const saved=P.snapshot().rooms.find(r=>r.id==='room-2');
          check(saved.wallColor===__STALE__.wallColor,'旧存档照常读进来，格式没变：'+JSON.stringify(saved));
          const marked=[]; W.group.traverse(o=>{ if(o.isMesh&&o.geometry.attributes.yardRoom) marked.push(o); });
          const sample=code=>{ const out=[];
            for(const mesh of marked){ const a=mesh.geometry.attributes.yardRoom.array, c=mesh.geometry.userData.timeColors.dusk.array;
              for(let v=0;v<a.length;v++) if(a[v]===code) out.push(c[v*3],c[v*3+1],c[v*3+2]); if(out.length) return out; }
            return out; };
          const loaded=sample(2).slice();
          check(loaded.length>0,'取得到 room-2 的墙');
          // 特意把房间文件的颜色设一次：墙一点不变，说明读档时画的就是文件里的颜色，不是存档里那个
          check(await P.setRoom('room-2',{wallColor:R2.wall,accentColor:R2.accent}),'设回文件颜色');
          await new Promise(r=>requestAnimationFrame(r)); frame(1);
          check(sample(2).every((v,i)=>Math.abs(v-loaded[i])<0.01),'旧存档的颜色没盖住 room-2 文件里的墙色');
          // 这次打开后特意换的颜色照样跟着走
          check(await P.setRoom('room-2',{wallColor:__STALE__.wallColor,accentColor:__STALE__.accentColor}),'特意换色');
          await new Promise(r=>requestAnimationFrame(r)); frame(1);
          check(sample(2).some((v,i)=>Math.abs(v-loaded[i])>0.02),'特意换的颜色画上了');
          check(!errors.length,'页面没有报错：'+errors.join(';'));
          document.body.textContent='YARD_ROOM_STALE_OK';
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''.replace('__STALE__', json.dumps(stale))
        yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_ROOM_STALE_OK', layout={'items': [], 'rooms': [stale]})


class RoomPreviewPageTests(unittest.TestCase):
    def test_warm_open_keeps_each_rooms_colour(self):
        """第二次打开走缓存：从缓存装进来的几何已经上过色，再装一次颜色也得对（不能乘两遍）。"""
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行房间配色检查')
        primed = r'''
        try {
          for (let i=0;i<1200&&!window.__ready;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready');
          document.body.textContent='YARD_ROOM_PRIMED';
        } catch(e){ document.body.textContent='FAILED: '+e.message; }
        '''
        check_again = r'''
        import * as THREE from 'three';
        const errors = []; addEventListener('error', e => errors.push(e.message));
        addEventListener('unhandledrejection', e => errors.push(String(e.reason)));
        try {
          for (let i=0;i<1200&&!window.__ready&&!errors.length;i++) await new Promise(r=>setTimeout(r,50));
          if (!window.__ready) throw Error('page not ready: '+errors.join(';'));
          const W=__world,P=W.props;
          const check=(ok,name)=>{if(!ok)throw Error(name);};
          const frame=n=>__bench(n,undefined,undefined,false);
          check(W.info.cacheHit===true,'第二次打开走的是磁盘缓存：'+JSON.stringify(W.info));
          const marked=[]; W.group.traverse(o=>{ if(o.isMesh&&o.geometry.attributes.yardRoom) marked.push(o); });
          const sample=code=>{ const out=[];
            for(const mesh of marked){ const a=mesh.geometry.attributes.yardRoom.array, c=mesh.geometry.userData.timeColors.dusk.array;
              for(let v=0;v<a.length;v++) if(a[v]===code) out.push(c[v*3],c[v*3+1],c[v*3+2]); if(out.length) return out; }
            return out; };
          const before=sample(1).slice();
          check(before.length>0&&Math.max(...before)>0.35,'从缓存装进来的内墙是亮的：'+Math.max(...before).toFixed(3));
          // 把现在屏幕上那套颜色原样再设一次（不是写死的某个值）：颜色只能乘一遍
          const r1=P.snapshot().rooms.find(r=>r.id==='room-1');
          check(await P.setRoom('room-1',{wallColor:r1.wallColor,accentColor:r1.accentColor}),'同色再设一次');
          await new Promise(r=>requestAnimationFrame(r)); frame(1);
          check(sample(1).every((v,i)=>Math.abs(v-before[i])<0.01),'缓存里的墙色没有再乘一遍');
          check(!errors.length,'页面没有报错：'+errors.join(';'));
          document.body.textContent='YARD_ROOM_WARM_OK';
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        yard_page.YardFirstPersonTests.run_page(self, edge, primed, 'YARD_ROOM_PRIMED', layout={'items': []})
        yard_page.YardFirstPersonTests.run_page(self, edge, check_again, 'YARD_ROOM_WARM_OK', layout={'items': []})

    def test_room_preview_opens_one_room_from_its_own_file(self):
        import functools, http.server, pathlib, shutil, tempfile, threading
        from tests.edge_flags import HEADLESS
        from tests.yard_server import run_edge
        from tests import test_yard_first_person

        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行单房预览检查')
        with tempfile.TemporaryDirectory(prefix='leswi-room-preview-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            shutil.copytree(test_yard_first_person.YARD, root / 'yard')

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *args):
                    pass

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions', '--disable-background-networking',
                    '--user-data-dir=' + str(root / 'profile'), '--dump-dom', '--virtual-time-budget=15000',
                    f'http://127.0.0.1:{server.server_port}/yard/room_preview.html?room=4'], timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr[-1000:])
                dom = result.stdout
                self.assertIn('room-4', dom)
                # 期望值从 room-4 自己的文件里读：房主换颜色、加家具，这项只跟着文件走，不写死
                self.assertIn(room_wall(4), dom)
                self.assertIn(f'房间文件里另写了 {room_pieces(4)} 件', dom)
                self.assertNotIn('data-room-preview-ready="failed"', dom)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


class RoomFilesTests(unittest.TestCase):
    def test_room_frames_and_colour_names(self):
        """每间房的坐标换算和颜色名：只有模块，不建院子，几秒跑完。"""
        import functools, http.server, pathlib, shutil, tempfile, threading
        from tests.edge_flags import HEADLESS
        from tests.yard_server import run_edge
        from tests import test_yard_first_person

        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行房间文件检查')
        script = r'''
        import { WORLD } from './yard_world.js';
        import * as RR from './yard_rooms.js';
        const check = (ok, name) => { if (!ok) throw Error(name); };
        try {
          const W = WORLD, m = W.metersPerUnit;
          for (let i = 0; i < 4; i++) {
            const f = RR.roomFrame(W, i);
            check(Math.abs(f.width - 4.0) < 0.01 && Math.abs(f.depth - 6.0) < 0.01, `room-${i + 1} 里面是 4.0 × 6.0 米：${f.width} × ${f.depth}`);
            const at = f.at(0.8, 3.7, 90);
            check(Math.abs((at.x - W.house.rooms[i][0]) * m - 0.8) < 1e-6, `room-${i + 1} 的 x 从西墙内面量起`);
            check(Math.abs((at.z - (W.house.z0 + W.house.wall)) * m - 3.7) < 1e-6, `room-${i + 1} 的 z 从北墙内面量起`);
            check(at.y === W.house.floor && at.rot === 90, `room-${i + 1} 站在地板上，朝向照抄`);
          }
          const pal = RR.roomPalette();
          const expected = {};
          RR.ROOMS.forEach((room,i)=>{
            for(const [kind,fallback,jitter] of [['quilt','#9fb4d8',0.03],['quilt2','#86a0cb',0.03],
              ['curtain','#dcc6a6',0.025],['curtain2','#c8ae8a',0.025]])
              expected[`room${i+1}${kind}`]=[room[kind]??fallback,jitter];
            for(const [name,color] of Object.entries(room.materials||{}))
              expected[`room${i+1}material_${name}`]=[color,0.012];
          });
          check(Object.keys(pal).sort().join()===Object.keys(expected).sort().join(),
            '颜色名按每间房四种布料及实际 materials 计算：'+Object.keys(pal).length+' / '+Object.keys(expected).length);
          check(Object.entries(expected).every(([key,value])=>JSON.stringify(pal[key])===JSON.stringify(value)),
            '每个颜色名的颜色和抖动量都符合规则');
          const quiltOf = i => RR.ROOMS[i].quilt ?? '#9fb4d8', quilt2Of = i => RR.ROOMS[i].quilt2 ?? '#86a0cb';
          const curtainOf = i => RR.ROOMS[i].curtain ?? '#dcc6a6', curtain2Of = i => RR.ROOMS[i].curtain2 ?? '#c8ae8a';
          check(pal.room1quilt[0] === quiltOf(0) && pal.room1curtain2[0] === curtain2Of(0), 'room-1 的床品和窗帘来自它的文件');
          check(pal.room4quilt[0] === quiltOf(3) && pal.room4curtain[0] === curtainOf(3), 'room-4 的颜色来自它的文件');
          check([0, 1, 2, 3].every(i => pal[`room${i + 1}quilt2`][0] === quilt2Of(i) && pal[`room${i + 1}curtain`][0] === curtainOf(i)),
            '四间房的床品和窗帘都按各自文件的颜色进调色板');
          check(RR.ROOMS.map(r => r.owner).join(',') === 'claude,gpt,codex,deepseek', '四份文件的归属和顺序');
          check(RR.ROOMS.every(r => /^#[\da-f]{6}$/i.test(r.wall) && /^#[\da-f]{6}$/i.test(r.accent)), '墙色和墙脚色就写在各人的文件里');
          document.body.textContent = 'ROOM_FILES_OK';
        } catch (e) { document.body.textContent = 'FAILED: ' + e.stack; }
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-room-files-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            shutil.copytree(test_yard_first_person.YARD, root / 'yard')
            (root / 'yard/check.html').write_text(
                '<meta charset="utf-8"><body><script type="module">' + script + '</script>', encoding='utf-8')

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *args):
                    pass

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions', '--disable-background-networking',
                    '--user-data-dir=' + str(root / 'profile'), '--dump-dom', '--virtual-time-budget=8000',
                    f'http://127.0.0.1:{server.server_port}/yard/check.html'], timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr[-1000:])
                self.assertIn('<body>ROOM_FILES_OK</body>', result.stdout, result.stdout[-2000:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == '__main__':
    unittest.main()
