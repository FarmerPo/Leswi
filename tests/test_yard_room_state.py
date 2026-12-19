"""Room/fixture persistence and shape bindings, using disposable data and a tiny browser scene."""
import copy
import functools
import http.server
import json
import pathlib
import shutil
import tempfile
import threading
import unittest

from memorynet import yard_layout
from memorynet.web import find_edge
from tests.edge_flags import HEADLESS
from tests.yard_server import run_edge
from tests import test_yard_first_person as yard_page


STATE = {
    'items': [],
    'rooms': [{'id': 'room-3', 'owner': 'codex', 'wallColor': '#fbf6ec', 'accentColor': '#8095ac'}],
    'fixtures': [
        {'id': 'room-3-front', 'kind': 'door', 'open': False},
        {'id': 'room-3-north-west', 'kind': 'curtain', 'open': False},
        {'id': 'room-3-lamp', 'kind': 'lamp', 'enabled': True, 'brightness': 0.25},
    ],
}


class YardRoomStateTests(unittest.TestCase):
    def test_lamp_and_room_writes_keep_real_yard_geometry_and_routes(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行房间页面检查')
        script = r'''
        try {
          for(let i=0;i<1200&&!window.__ready;i++)await new Promise(r=>setTimeout(r,50));
          if(!window.__ready)throw Error('page not ready');
          const W=__world,P=W.props;await P.ready;
          for(let i=0;i<2400&&__yardTime.busy;i++)await new Promise(requestAnimationFrame);
          const check=(ok,name)=>{if(!ok)throw Error(name);};
          const geometry=W.group.children.filter(o=>o.isMesh).map(o=>o.geometry);
          const nodes=__yardNav.nodes.slice(), before=W.lighting.ms, time=__yardTime.current;
          const lamp=W.dynamicLights.get('floor-lantern'), power=lamp.k;
          let layouts=0;addEventListener('yard-layout-changed',()=>layouts++);
          check(await P.setFixture('floor-lantern',{enabled:false}), 'lamp off saves over real HTTP');
          check(!lamp.enabled,'actual dynamic lamp switched off');
          check(await P.setFixture('floor-lantern',{enabled:true,brightness:0.25}), 'lamp dim saves');
          check(lamp.enabled&&Math.abs(lamp.k-power*0.25)<1e-8,'actual dynamic lamp dimmed');
          check(await P.setRoom('room-3',{wallColor:'#fbf6ec',accentColor:'#8095ac'}),'room state saves');
          const stored=await(await fetch('/api/yard/layout')).json();
          check(stored.rooms[2].owner==='codex'&&stored.rooms[2].accentColor==='#8095ac','room ownership and colour persist');
          check(stored.fixtures.find(f=>f.id==='floor-lantern').brightness===0.25,'lamp state persists');
          await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame);
          check(!layouts&&!W.lightingPending&&!__yardTime.busy&&W.lighting.ms===before&&__yardTime.current===time,'no layout bake requested');
          check(W.group.children.filter(o=>o.isMesh).every((o,i)=>o.geometry===geometry[i]),'all terrain geometry retained');
          check(__yardNav.nodes.length===nodes.length&&__yardNav.nodes.every((n,i)=>n===nodes[i]),'route graph retained');
          check(await P.load()&&lamp.enabled&&Math.abs(lamp.k-power*0.25)<1e-8,'HTTP reload reapplies actual lamp');
          check(W.lighting.layout===JSON.stringify(P.snapshot()),'bake identity stays current after state reload');
          document.body.textContent='YARD_ROOM_LIVE_OK';
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        yard_page.YardFirstPersonTests.run_page(self, edge, script, 'YARD_ROOM_LIVE_OK', budget=100000, timeout=180, layout={'items': []})

    def test_states_survive_reread_and_old_layouts_still_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix='leswi-room-state-') as folder:
            root = pathlib.Path(folder)
            for body in [STATE, {'items': []}]:
                self.assertEqual(yard_layout.save(root, json.dumps(body).encode()), body)
                self.assertEqual(yard_layout.read(root), body)
            self.assertEqual(yard_layout.reset(root, b'{}'), {'items': []})

    def test_bad_state_never_replaces_the_saved_file(self):
        cases = []
        for key, values in {
            'rooms': [None, {}, STATE['rooms'] * 2, [{'id': 'room-5'}]],
            'fixtures': [None, {}, STATE['fixtures'] * 2, [{'id': '../door', 'kind': 'door', 'open': True}]],
        }.items():
            for value in values:
                body = copy.deepcopy(STATE)
                body[key] = value
                cases.append(body)
        for index, field, values in [
            (0, 'open', [1, None, 'false']), (1, 'open', [0, []]),
            (2, 'enabled', [1, None]), (2, 'brightness', [True, -1, 1.1, float('nan'), float('inf')]),
        ]:
            for value in values:
                body = copy.deepcopy(STATE)
                body['fixtures'][index][field] = value
                cases.append(body)
        for field, value in [('owner', 'stranger'), ('wallColor', 'red'), ('accentColor', '#fff'), ('id', ['room-1'])]:
            body = copy.deepcopy(STATE)
            body['rooms'][0][field] = value
            cases.append(body)
        with tempfile.TemporaryDirectory(prefix='leswi-room-invalid-') as folder:
            root = pathlib.Path(folder)
            yard_layout.save(root, json.dumps(STATE).encode())
            original = (root / yard_layout.FILENAME).read_bytes()
            for body in cases:
                with self.subTest(body=body), self.assertRaises(ValueError):
                    yard_layout.save(root, json.dumps(body).encode())
                self.assertEqual((root / yard_layout.FILENAME).read_bytes(), original)

    def test_browser_bindings_moves_failure_rollback_and_multiple_shelves(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法运行房间互动检查')
        yard = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui/yard'
        script = r'''
        import * as THREE from './three/three.module.js';
        import { makeYardProps, makeRoomState, ROOM_DEFAULTS } from './yard_props.js';
        import { lieSeats } from './yard_input.js';
        try {
          let checks = 0;
          const check = (ok, name) => { checks++; if (!ok) throw Error(name); };
          const fixtureRows=[{id:'door',kind:'door',open:false},{id:'lamp',kind:'lamp',enabled:false,brightness:0.25}];
          const early=makeRoomState(),late=makeRoomState();
          early.apply({fixtures:fixtureRows.slice().reverse()});
          for(const f of fixtureRows){early.bindFixture(f,()=>{});late.bindFixture(f,()=>{});}
          late.apply({fixtures:fixtureRows});
          check(JSON.stringify(early.snapshot())===JSON.stringify(late.snapshot()),'saved fixtures and late bindings have one cache identity');
          const state = makeRoomState();
          check(state.snapshot().rooms.map(r => r.owner).join() === 'claude,gpt,codex,deepseek', 'fixed room order');
          let room, curtain, curtainUpdates = 0;
          state.bindRoom('room-3', r => room = r);
          state.bindFixture({id:'curtain',kind:'curtain',open:true}, s => {curtain=s;curtainUpdates++;});
          const saved = state.snapshot(); saved.rooms[2].wallColor='#123456'; saved.fixtures[0].open=false;
          state.apply(saved);
          check(room.wallColor==='#123456' && !curtain.open && curtainUpdates===2, 'separate room and curtain bindings');
          check(state.snapshot().rooms[1].wallColor===ROOM_DEFAULTS[1].wallColor, 'other room unchanged');
          room.wallColor='#ffffff'; curtain.open=true;
          check(state.snapshot().rooms[2].wallColor==='#123456' && !state.snapshot().fixtures[0].open, 'binding cannot mutate state');
          const original=JSON.stringify(state.snapshot());
          for(const bad of [{rooms:null},{fixtures:null},{fixtures:[{id:'x',kind:'lamp',enabled:true,brightness:NaN}]}]) {
            let refused=false; try{state.apply(bad);}catch{refused=true;}
            check(refused && JSON.stringify(state.snapshot())===original, 'invalid state is atomic');
          }
          state.apply({}); check(state.snapshot().rooms[2].wallColor===ROOM_DEFAULTS[2].wallColor && state.snapshot().fixtures[0].open, 'old layout defaults');
          const scene=new THREE.Scene(), m=0.034;
          const make=(id,x,z,w=10,d=10,extra={})=>{
            const object=new THREE.Group(); object.position.set(x,0,z); scene.add(object);
            return {id,object,rect:[x-w/2,z-d/2,x+w/2,z+d/2],...extra};
          };
          const bed=make('bed',0,0,60,40,{lie:{seatY:12,hip:[10,12,0],headPoint:[24,12,0],exits:[[10,0,-32],[10,0,32]]}});
          const chair=make('chair',-80,0,10,10,{seat:{points:[{stand:[0,0,20],sit:[0,12,0],yaw:0,boxes:[[[-5,0,-5],[5,12,5]]]}]}});
          const shelf1=make('shelf-1',-80,-100,10,30,{slots:[[-80,15,-100]],slotWidths:[10]});
          const shelf2=make('shelf-2',80,-100,10,30,{slots:[[80,15,-100]],slotWidths:[10]});
          const book1=make('book-1',-80,-100,2,2,{book:true});book1.object.position.y=15;
          const book2=make('book-2',80,-100,2,2,{book:true});book2.object.position.y=15;
          const fixed=make('door',100,100,10,2,{fixed:true});
          const items=[bed,chair,shelf1,shelf2,book1,book2,fixed], FURN=[];
          const W={metersPerUnit:m,house:{doors:[200],doorW:1.4/m,z1:-200,wall:6,doorIn:13,backDoors:[],steps:[]},
            fence:{front:600,back:-600},bridge:{a:[-500,400],b:[-400,400],w:20},
            stepping:{x0:400,count:1,depth:10,gap:0,z0:300,z1:310},deck:{in0:400,in1:420,z0:400}};
          const P=makeYardProps({scene,items,W,FURN,blocks:[],floorAt:()=>({on:'grass',y:0}),layout:{items:[]}});
          await P.ready;
          let stored, fail=false, geometryChanges=0, stateChanges=0, lamp;
          addEventListener('yard-layout-changed',()=>geometryChanges++);
          addEventListener('yard-state-changed',()=>stateChanges++);
          window.fetch=async(url,options)=>{if(fail)throw Error('write failed');stored=JSON.parse(options.body);return new Response(JSON.stringify(stored));};
          P.bindFixture({id:'lamp',kind:'lamp',enabled:true,brightness:1},s=>lamp=s);
          P.bindFixture({id:'curtain',kind:'curtain',open:true},s=>curtain=s);
          check(await P.setFixture('lamp',{brightness:0.25,enabled:false}), 'save lamp');
          check(!lamp.enabled && lamp.brightness===0.25 && stored.fixtures.find(f=>f.id==='lamp').brightness===0.25, 'lamp binding and persistence');
          check(await P.setFixture('curtain',{open:false}) && !curtain.open, 'close curtain binding');
          check(await P.setRoom('room-3',{accentColor:'#8095ac'}), 'save independent wall');
          check(geometryChanges===0 && stateChanges===3, 'state changes never request geometry/nav rebakes');
          check(!await P.setFixture('lamp',{id:'another'}), 'cannot rename a fixture');
          fail=true;check(!await P.setFixture('lamp',{enabled:true}) && !lamp.enabled, 'failed save rolls back binding');fail=false;
          const reload=structuredClone(stored);check(await P.load(reload), 'reload states');
          check(!lamp.enabled && !curtain.open && P.snapshot().rooms[2].accentColor==='#8095ac', 'states survive reload');
          check(!P.begin('door') && !P.moving, 'fixed door cannot enter carry mode');
          const node=bed.lie.point, sides=lieSeats(node), old=sides[0].getWorldPosition(new THREE.Vector3());
          const oldHip=chair.seats[0].localToWorld(chair.seats[0].userData.sit.clone());
          check(P.begin('bed') && P.preview(0,160,90), 'move and rotate a bed');
          const hip=bed.object.localToWorld(node.userData.hip.clone());
          check(sides[0].getWorldPosition(new THREE.Vector3()).distanceTo(old)>100 && Math.abs(hip.z-(bed.object.position.z-10))<0.01, 'lying hip and exit follow transformed bed');
          check(!await P.setFixture('lamp',{enabled:true}), 'state write cannot race a move'); P.cancel();
          check(P.begin('chair') && P.preview(-80,160,90), 'move explicit seat');
          check(chair.seats[0].localToWorld(chair.seats[0].userData.sit.clone()).distanceTo(oldHip)>100, 'seat follows furniture');P.cancel();
          check(book1.shelf==='shelf-1' && book2.shelf==='shelf-2' && book1.slot===0 && book2.slot===0, 'same slot index is independent per shelf');
          const beforeBook=book2.object.getWorldPosition(new THREE.Vector3());
          check(P.begin('shelf-1') && P.preview(-80,-160,90), 'move first shelf');
          check(book2.object.getWorldPosition(new THREE.Vector3()).equals(beforeBook) && book1.object.parent===shelf1.object, 'only own books follow');P.cancel();
          check(P.begin('chair') && P.preview(200,-242,0), 'former inward door sweep no longer excludes furniture');P.cancel();
          check(await P.reset() && lamp.enabled && lamp.brightness===1 && curtain.open, 'reset restores fixture defaults');
          document.body.textContent='YARD_ROOM_STATE_OK '+checks;
        }catch(e){document.body.textContent='FAILED: '+e.stack;}
        '''
        with tempfile.TemporaryDirectory(prefix='leswi-room-browser-', ignore_cleanup_errors=True) as folder:
            root = pathlib.Path(folder)
            shutil.copytree(yard, root, dirs_exist_ok=True)
            with (root / 'yard_input.js').open('a', encoding='utf-8') as stream:
                stream.write('\nexport { lieSeats };\n')
            head = '<meta charset="utf-8"><script type="importmap">{"imports":{"three":"./three/three.module.js"}}</script>'
            (root / 'check.html').write_text(head + '<body><script type="module">' + script + '</script>', encoding='utf-8')

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *args):
                    pass

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_edge([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                    '--disable-background-networking', '--user-data-dir=' + str(root / 'profile'),
                    '--dump-dom', '--virtual-time-budget=5000', f'http://127.0.0.1:{server.server_port}/check.html'], timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr[-1000:])
                self.assertIn('<body>YARD_ROOM_STATE_OK ', result.stdout, result.stdout[-3000:])
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
