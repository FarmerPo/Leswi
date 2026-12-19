"""Member sidebar polish against production UI and synthetic APIs, never a user's account."""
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
from tests import test_b_layout_ui as fixture, test_window_actions_ui as actions


CHECK = fixture.CHECK.split('(async()=>{', 1)[0] + r'''
const baseFetch = window.fetch;
const settings = {version:'dev',builtin:[],connections:[],added:[],presets:[],power:[],plugins:[],skills:[],
 names:[],standing:[],skill_spaces:[],joins_work:[],drawers:[],default_drawer:'',draw_engine:'codex',
 watch:{state:{},repairs:false},backups:{items:[],pending:null},gallery:{usage:0,cap:2048,count:0}};
const workImport = {id:'work-import',state:'review',mode:'manual',helper:'codex',dialogue:[],members:{},
 conversations:[{id:'old-chat',title:'工作聊天',speakers:[],time_span:[],sample:[],messages:2}],
 cards:[{id:'old-card',name:'旧角色卡',text:'测试用角色卡'}]};
window.fetch = async (url, options={}) => {
 const path=new URL(url,location.href).pathname;
 if(path==='/api/settings')return Response.json(settings);
 if(path==='/api/do/plugin_inbox')return Response.json({cards:[],installed:[]});
 if(path==='/api/do/import_assistant_open'||path==='/api/do/import_assistant_view')return Response.json(workImport);
 return baseFetch(url,options);
};
(async()=>{
 let checks=0;const check=(ok,why)=>{checks++;if(!ok)throw Error(why);};
 const stage=s=>realFetch('/trace',{method:'POST',body:JSON.stringify({stage:s})});
 await stage('start');
 localStorage.clear();I18N.set('zh');fake=fresh('demo');S=fake;wire();await showSpace(S);await loadThread();
 const side=()=>{if(!$('sidebar').checkVisibility())$('sidebarToggle').click();};side();
 const rows=()=>[...$('members').querySelectorAll('.member')];
 const aligned=()=>{
  const xs=rows().slice(0,3).map(r=>{const b=r.querySelector('.quota-ring').getBoundingClientRect();return b.left+b.width/2;});
  check(Math.max(...xs)-Math.min(...xs)<0.5,'用量圆环没有纵向对齐 '+xs);
  for(const row of rows()){
   const quota=row.querySelector('.member-quota'),state=row.querySelector('.member-state');
   if(!quota.hidden)check(quota.getBoundingClientRect().right<=state.getBoundingClientRect().left,'用量与状态重叠');
   const name=row.querySelector('.name');check(name.scrollWidth<=name.clientWidth+1,'成员名字被裁切 '+name.textContent);
  }
 };
 Object.assign(S.members[3],{api:true});
 quotaRows=[{member:S.members[3].id,billing:'api',balance:{currency:'USD',total:'30.68'},updated:1,note:'Synthetic balance'}];
 for(const theme of ['light','dark'])for(const lang of ['zh','en']){
  applyTheme(theme);I18N.set(lang);
  for(const member of S.members)Object.assign(member,{ok:true,status:'已登录',busy:false,selected_model:'long-test-model-name',effort:'high'});
  S.members[1].busy=true;renderSide();await frame();side();
  check(rows().length===4,'已接入的成员丢了');
  check(!$('members').querySelector('.mini'),'正常或忙的成员不应生成登录按钮');
  aligned();
  const heading=document.querySelector('.member-heading');
  check(getComputedStyle(heading).fontSize==='14px','成员标题太小');
  check(getComputedStyle(rows()[0].querySelector('.member-model')).fontSize==='13px','成员模型小字没有放大');
  check(getComputedStyle(rows()[0].querySelector('.member-state')).fontSize==='14px','成员状态小字没有放大');
  check(getComputedStyle($('historyBtn')).fontSize==='14px','主界面顶栏小字没有放大');
  check(getComputedStyle($('powerBtn')).fontSize==='13px','输入区权限小字没有放大');
  check(getComputedStyle($('progressToggle')).fontSize==='14px','工作进度小字没有放大');
  const bubble=document.querySelector('#thread .bubble');
  if(bubble)check(parseFloat(getComputedStyle(bubble).fontSize)>=14.5,'正文意外缩小');
  for(const id of ['addMember','recheckMembers']){
   const b=$(id),r=b.getBoundingClientRect();
   check(r.width>=28&&r.height>=28,'标题按钮触点太小 '+id);
   check(getComputedStyle(b.querySelector('.ico')).width==='18px','标题图标太小 '+id);
   b.focus();check(document.activeElement===b,'标题按钮不能键盘聚焦 '+id);
  }
  check($('addMember').getAttribute('aria-label')===(lang==='en'?'Add a member':'添加成员'),'添加成员没有随界面翻译');
  // Both builds: the dev build has a home, the user build carries none (nohome.py).
  for(const home of [true,false]){
   S.home=home;renderTop();await frame();
   check($('openHome').hidden===!home,home?'有院子时「家」入口被藏了':'没院子时「家」入口还在');
   S.spaces.push({id:'carried-life',name:'陪伴聊天',life:'single'});
   renderSpaceCategory();
   check(!$('lifeTab').hidden,'陪伴区标签被藏了');
   check(!document.querySelector('[data-new-space="life"]').hidden,'没有新建陪伴区');
   check(!document.querySelector('[data-new-space="work"]').hidden,'新建工作区被藏了');
   S.spaces.pop();renderSpaceCategory();
   for(const id of [...(home?['openHome']:[]),'statsBtn','openSettings']){
    const b=$(id),r=b.getBoundingClientRect();
    check(getComputedStyle(b).fontSize==='14px','底部文字太小 '+id);
    check(r.height>=40&&r.right<=innerWidth&&r.bottom<=innerHeight,'底部入口被挤出窗口 '+id);
    if(b.querySelector('.ico'))check(getComputedStyle(b.querySelector('.ico')).width==='18px','底部图标太小 '+id);
   }
  }
  const slot=rows()[0].querySelector('.member-quota').getBoundingClientRect().x;
  S.members[1].ok=false;S.members[1].busy=false;S.members[1].status='登录已失效';renderSide();await frame();
  const reconnect=rows()[1].querySelector('.mini');
  check(reconnect&&reconnect.checkVisibility(),'失效成员没有登录入口');
  check(reconnect.textContent===(lang==='en'?'Sign in':'登录'),'失效成员入口文案不对 '+reconnect.textContent);
  aligned();check(Math.abs(rows()[0].querySelector('.member-quota').getBoundingClientRect().x-slot)<0.5,'错误状态改变了用量轴');
  S.members[1].ok=null;renderSide();check(!rows()[1].querySelector('.mini'),'检查中不应催登录');
  S.members[1].ok=true;S.members[1].status='已登录';
  S.members.push({id:'not-ready',label:'Not ready',ok:false,status:'未登录'});renderSide();
  check(rows().length===4,'从未登录的成员不应出现在成员栏');S.members.pop();
  await stage(theme+' '+lang+' settings');
  settingsTop=999;settingsTab='about';
  const opening=$('addMember').onclick();await stage('shortcut dispatched');await opening;await stage('settings drawn');await frame();await stage('settings framed');
  check(!$('modal').hidden&&settingsTab==='members','加号没有直达成员设置');
  check(!$('dialog').querySelector('[data-set-tab="members"]').hidden,'成员设置没有实际显示');
  check($('dialog').querySelector('[data-set-tab="about"]').hidden,'错误打开了其他设置页');
  check(getComputedStyle($('dialog')).getPropertyValue('--ui-small').trim()==='11px','主界面字号污染了设置弹窗');
  await stage('before settings close');
  $('dialog').querySelector('[data-close]').click();await frame();await stage('after settings close');
  const before=requests.filter(r=>r.path==='/api/do/recheck').length;
  await $('recheckMembers').onclick({currentTarget:$('recheckMembers')});
  check(requests.filter(r=>r.path==='/api/do/recheck').length===before+1,'刷新入口坏了');
  $('recheckMembers').disabled=false;
  await stage(theme+' '+lang+' complete');
 }
 // Both work and companion rooms use the same member-settings shortcut.
 fake=fresh('single');S=fake;await showSpace(S);await loadThread();side();
 await $('addMember').onclick();await frame();
 check(settingsTab==='members'&&!$('dialog').querySelector('[data-set-tab="members"]').hidden,'陪伴区加号跳转失败');
 $('dialog').querySelector('[data-close]').click();
 // Companion settings are available whether the build includes the home or not.
 for(const home of [true,false]){
  S.home=home;settings.companion_features={enabled:true,proactive:true};
  settings.plugins=[{id:'fish',name:'大肥鱼',type:'persona',kind:'陪伴人设',description:'',state:'on',problem:''}];
  settingsTop=null;settingsTab='addons';addonsTab='plugins';await openSettings();await frame();
  const box=$('dialog');
  check(!!box.querySelector('[data-plugin-tick="fish"]'),'人设插件没列出来');
  check(!!box.querySelector('[data-persona="fish"]'),'没有编辑人设');
  check(!!box.querySelector('[data-companion-feature="enabled"]'),'没有陪伴功能');
  check(!$('settingsVoice').hidden,'陪伴语音被藏了');
  box.querySelector('[data-close]').click();await frame();
  settings.joins_work=['fish'];
  settingsTop=null;settingsTab='addons';addonsTab='plugins';await openSettings();await frame();
  check($('dialog').querySelector('[data-joins="fish"]')?.checked,'「也加入工作群」入口或状态丢了');
  $('dialog').querySelector('[data-close]').click();await frame();
  settings.joins_work=[];
 }
 settings.plugins=[];delete settings.companion_features;
 // Empty accounts still retain the existing onboarding entry, as well as the new shortcut.
 S.members=[];renderSide();check($('members').querySelector('.member-connect'),'空成员提示丢了');
 check($('addMember').checkVisibility(),'空列表没有添加入口');
 fake=fresh('demo');S=fake;await showSpace(S);await loadThread();side();
 for(const home of [true,false]){
  S.home=home;S.welcome={step:3};await renderGuide();
  check(!!document.querySelector('[data-onboarding="life"]'),'首次引导没有陪伴区入口');
  check(!!document.querySelector('[data-onboarding="work"]'),'首次引导没有工作区入口');
  $('firstScreen').close();delete S.welcome;
  await openImportAssistant(S.space.id,'work');await frame();
  check(!!$('importDraft'),'工作导入的角色卡起草入口丢了');
  check(!!document.querySelector('[name="import-card"]'),'工作导入的角色卡选项丢了');
  check(!!document.querySelector('[data-import-pick="old-chat"]')&&!$('importCommit').disabled,'工作聊天无法确认导入');
  $('importClose').click();
 }
 S.members[1].busy=true;I18N.set(new URLSearchParams(location.search).get('lang')||'zh');
 applyTheme(new URLSearchParams(location.search).get('theme')||'light');renderSide();await frame();
 check(failures.length===0,'脚本异常 '+failures.join(';'));
 await realFetch('/result',{method:'POST',body:JSON.stringify({ok:true,checks})});
})().catch(async e=>{await realFetch('/result',{method:'POST',body:JSON.stringify({ok:false,error:String(e),stack:e.stack})});});
</script>'''


class SidebarMemberControlsUITests(unittest.TestCase):
    def test_controls_alignment_sizes_and_bilingual_settings_navigation(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge')
        with tempfile.TemporaryDirectory(prefix='leswi-member-controls-') as folder:
            root = Path(folder)
            with patch.object(actions, 'CHECK', CHECK):
                actions.prepare(root)
            done, results, stages = threading.Event(), [], []

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    if self.path == '/trace':
                        stages.append(data)
                    else:
                        results.append(data)
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'ok')
                    if self.path != '/trace':
                        done.set()

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for w, h in [(1440, 960), (1280, 842), (800, 844), (390, 844), (1440, 600)]:
                    with self.subTest(w=w, h=h):
                        done.clear()
                        proc = subprocess.Popen([edge, *HEADLESS, '--no-first-run', '--disable-background-networking',
                            f'--window-size={w},{h}', '--user-data-dir='+str(root/f'profile-{w}-{h}'),
                            f'http://127.0.0.1:{server.server_port}/'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        try:
                            self.assertTrue(done.wait(45), '侧栏检查未返回 '+str(stages[-5:]))
                            self.assertTrue(results[-1].get('ok'), results[-1])
                            self.assertGreater(results[-1]['checks'], 100)
                            print('MEMBER_CONTROLS_OK', w, h, results[-1]['checks'])
                        finally:
                            if os.name == 'nt':
                                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            else:
                                proc.terminate()
                            proc.wait(timeout=15)
            finally:
                server.shutdown()
                server.server_close()
