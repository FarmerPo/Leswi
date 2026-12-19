"""Real sidebar UI with fake APIs: full models, drag persistence, companion ordering and previews."""
import functools
import http.server
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS
from tests import test_window_actions_ui as actions, test_b_layout_ui as fixture


CHECK = fixture.CHECK.split('(async()=>{', 1)[0] + r'''
const originalFetch = window.fetch;
let savedOrder=[], rejectOrder=false;
window.fetch = async (url, options={}) => {
 const path=new URL(url,location.href).pathname, body=options.body?JSON.parse(options.body):{};
 if(path==='/api/do/attention_settings'){
  if(rejectOrder)return Response.json({error:'测试保存失败'},{status:500});
  if(body.work_space_order)savedOrder=[...body.work_space_order];
  return Response.json({work_space_order:savedOrder});
 }
 return originalFetch(url,options);
};
(async()=>{
 let checks=0;const check=(ok,why)=>{checks++;if(!ok)throw Error(why);};
 const visible=el=>el.checkVisibility();
 const modelNames=['gpt-6.2-super-long-reasoning-model','claude-opus-4-7','gpt-6.1-something-long','deepseek-v4'];
 people.forEach((m,i)=>Object.assign(m,{selected_model:modelNames[i],effort:'high',avatar:'data:image/svg+xml,%3Csvg xmlns="http://www.w3.org/2000/svg" width="40" height="40"%3E%3Crect width="40" height="40" fill="%239badb2"/%3E%3C/svg%3E'}));
 rooms[2].members=['claude'];rooms[2].preview='瑶：你好 <img src=x onerror=alert(1)>';rooms[2].latest_at=10;
 rooms[3].members=['claude','gpt'];rooms[3].preview='【图片】';rooms[3].latest_at=30;
 localStorage.clear();I18N.set('zh');fake=fresh('demo');S=fake;wire();await showSpace(S);await loadThread();
 const side=()=>{if(!visible($('sidebar')))$('sidebarToggle').click();};side();
 const work=()=>[...document.querySelectorAll('#spaces .space:not(.life)')];
 const life=()=>[...document.querySelectorAll('#spaces .space.life')];
 for(const theme of ['light','dark']){
  applyTheme(theme);renderSide();await frame();
  check(document.querySelector('.brand svg.logo path'),'品牌没有接上新矢量图形');
  for(const [index,row] of [...$('members').querySelectorAll('.member')].entries()){
   const model=row.querySelector('.member-model'),effort=row.querySelector('.member-effort'),name=row.querySelector('.name');
   check(model.textContent.startsWith(modelNames[index]+' · '),'模型信息没有保留');
   check(effort.textContent.length>0,'思考档位没显示');
   check(model.title.includes(modelNames[index])&&model.title.includes(effort.textContent),'悬停没有完整模型与档位');
   check(getComputedStyle(model).whiteSpace==='nowrap','用户要求保持紧凑，不应折行');
   check(row.offsetHeight<=52&&model.getBoundingClientRect().height<=20,'成员区被加层撑高');
   check(getComputedStyle(model).fontSize==='13px','模型小字没有按主界面字号放大');
   check(getComputedStyle(row.querySelector('.member-state')).fontSize==='14px','状态字号太小');
   check(name.scrollWidth<=name.clientWidth+1,'成员姓名裁切');
   check(row.querySelector('.member-state').textContent==='空闲','状态文案没改');
  }
  S.members[0].busy=true;S.members[1].ok=false;S.members[1].status='连接出错';renderSide();
  check($('members').querySelector('.member-model').textContent.startsWith(modelNames[0]),'忙时隐藏档位');
  check($('members').querySelectorAll('.member-model')[1].textContent.startsWith(modelNames[1]),'错误时隐藏档位');
  S.members[0].busy=false;S.members[1].ok=true;renderSide();
  $('lifeTab').click();await frame();
  check(life()[0].dataset.spaceId==='group','没有按最近消息排序');
  check(life()[0].querySelector('.companion-preview').textContent==='【图片】','图片没有摘要');
  check(life()[1].querySelector('.companion-name').textContent==='单聊示例','陪伴名字不见了');
  check(life()[1].querySelectorAll('img').length===1,'单聊不是一张头像');
  check(!life()[1].querySelector('.companion-preview img'),'消息摘要当作HTML执行');
  check(life()[0].querySelector('.companion-group-avatar img'),'群聊头像不见了');
  check(life().every(b=>!b.draggable),'陪伴列表不应手动排序');
  rooms[2].latest_at=40;renderSide();check(life()[0].dataset.spaceId==='single','新回复没有挪到最前');
  rooms[2].latest_at=10;
  $('workTab').click();await frame();
 }
 const first=work()[0], target=work()[1], transfer=new DataTransfer(),r=target.getBoundingClientRect();
 first.dispatchEvent(new DragEvent('dragstart',{bubbles:true,dataTransfer:transfer}));
 target.dispatchEvent(new DragEvent('dragover',{bubbles:true,cancelable:true,dataTransfer:transfer,clientY:r.bottom-1}));
 target.dispatchEvent(new DragEvent('drop',{bubbles:true,cancelable:true,dataTransfer:transfer,clientY:r.bottom-1}));
 await wait(()=>!workOrderSaving);check(savedOrder.join(',')==='other,demo','拖动顺序没保存');
 check(work()[0].dataset.spaceId==='other','拖动没有换位置');
 const current=document.querySelector('#spaces .space.current');
 check(current.nextElementSibling.classList.contains('lane-row'),'附栏没有跟随工作区');
 attentionPrefs={work_space_order:[...savedOrder]};renderSide();check(work()[0].dataset.spaceId==='other','重画丢排序');
 work()[1].dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowUp',altKey:true,bubbles:true,cancelable:true}));
 await wait(()=>!workOrderSaving);check(savedOrder.join(',')==='demo,other','键盘排序没保存');
 rejectOrder=true;await moveWorkSpace('demo','other',true);
 check(work()[0].dataset.spaceId==='demo','保存失败没有恢复位置');rejectOrder=false;
 attentionPrefs.life_hidden=true;renderSide();check($('lifeTab').hidden&&life().length===0,'隐藏陪伴区漏摘要');
 attentionPrefs.life_hidden=false;renderSide();$('lifeTab').click();
 check(life().length===2,'恢复陪伴区没有恢复摘要');
 I18N.set('en');renderSide();await frame();check($('members').querySelector('.member-state').textContent==='Idle','空闲漏英文');
 I18N.set('zh');await frame();
 if(innerWidth<=560)$('closeSidebar').click();
 check(document.documentElement.scrollWidth<=innerWidth,'窄窗口页面横向溢出');
 check(failures.length===0,'脚本异常 '+failures.join(';'));
 await realFetch('/result',{method:'POST',body:JSON.stringify({ok:true,checks})});
})().catch(async e=>{await realFetch('/result',{method:'POST',body:JSON.stringify({ok:false,error:String(e),stack:e.stack})});});
</script>'''


class SidebarPolishUITests(unittest.TestCase):
    def test_sidebar_at_desktop_narrow_mobile_and_short_sizes(self):
        edge=find_edge()
        if not edge:
            self.skipTest('没有 Edge')
        with tempfile.TemporaryDirectory(prefix='leswi-sidebar-') as folder:
            root=Path(folder)
            with patch.object(actions,'CHECK',CHECK):
                actions.prepare(root)
            done,results=threading.Event(),[]
            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self,*args): pass
                def do_POST(self):
                    results.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                    self.send_response(200);self.end_headers();self.wfile.write(b'ok');done.set()
            server=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Handler,directory=str(root)))
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                for w,h in [(1440,960),(1280,842),(800,844),(390,844),(1440,600)]:
                    with self.subTest(w=w,h=h):
                        done.clear()
                        proc=subprocess.Popen([edge,*HEADLESS,'--no-first-run','--disable-background-networking',f'--window-size={w},{h}','--user-data-dir='+str(root/f'profile-{w}-{h}'),f'http://127.0.0.1:{server.server_port}/'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                        try:
                            self.assertTrue(done.wait(45),'侧栏测试未返回')
                            self.assertTrue(results[-1].get('ok'),results[-1])
                            self.assertGreater(results[-1]['checks'],80)
                            print('SIDEBAR_OK',w,h,results[-1]['checks'])
                        finally:
                            if os.name=='nt':
                                subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                            else: proc.terminate()
                            proc.wait(timeout=15)
            finally:
                server.shutdown();server.server_close()
