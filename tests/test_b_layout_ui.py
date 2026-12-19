"""B layout and review regressions against production UI scripts and fake local APIs.

The original window-action and chat-display suites now check the accepted B layout
in their own source, with all action, history, viewer, attachment and draft checks kept.
Run those suites directly; do not monkeypatch their assertions to get a green replay.
"""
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
from tests import test_window_actions_ui as actions


class BLayoutTests(unittest.TestCase):
    def test_b_layout_light_dark_sections_and_real_controls(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行 B 界面检查')
        with tempfile.TemporaryDirectory(prefix='leswi-b-layout-') as folder:
            root = Path(folder)
            with patch.object(actions, 'CHECK', CHECK):
                actions.prepare(root)
            # Used by the member/new space checks: only a fixture, not production profile data.
            finished, results = threading.Event(), []

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_POST(self):
                    if self.path != '/result':
                        self.send_error(404)
                        return
                    results.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'ok')
                    finished.set()

            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=str(root)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for width, height in ((1440, 960), (1280, 842), (1024, 844), (800, 800), (390, 844), (1440, 600)):
                    with self.subTest(width=width, height=height), (root / 'edge.log').open('wb') as log:
                        finished.clear()
                        process = subprocess.Popen([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                            '--disable-background-networking', f'--window-size={width},{height}',
                            '--user-data-dir=' + str(root / f'profile-{width}-{height}'),
                            f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                        try:
                            self.assertTrue(finished.wait(60), 'B 界面检查未回传结果')
                            self.assertTrue(results[-1].get('ok'), results[-1])
                            self.assertGreaterEqual(results[-1]['checks'], 100)
                            print('B_LAYOUT_OK:', width, height, results[-1]['checks'], 'browser assertions')
                        finally:
                            if os.name == 'nt':
                                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            else:
                                process.terminate()
                            process.wait(timeout=15)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


CHECK = r'''<script>
const realFetch = fetch.bind(window), requests = [], failures = [];
addEventListener('error', e => failures.push(e.message));
addEventListener('unhandledrejection', e => failures.push(String(e.reason)));
const tick = ms => new Promise(r=>setTimeout(r,ms));
const frame = () => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
const wait = async fn => {for(let i=0;i<200;i++){if(fn())return;await tick(10);}throw Error('等待超时 '+failures.join(';'));};
const rooms = [{id:'demo',name:'产品讨论'}, {id:'other',name:'另一个工作区'},
  {id:'single',name:'单聊示例',life:'single',life_type:'single'}, {id:'group',name:'群聊示例',life:'group'}];
const people = [{id:'gpt',label:'GPT',enabled:true,ok:true,can_choose_model:true},
  {id:'claude',label:'Claude',enabled:true,ok:true,can_choose_model:true},
  {id:'codex',label:'Codex',enabled:true,ok:true,can_choose_model:true},
  {id:'deepseek',label:'DeepSeek',enabled:true,ok:true,can_choose_model:true}];
const fresh = id => ({space:rooms.find(s=>s.id===id),spaces:rooms,life:!!rooms.find(s=>s.id===id).life,
  members:people.map(p=>({...p})),avatar_members:[],group_members:['gpt','claude'],
  modes:[{id:'auto',label:'自动',hint:'按你的话判断谁来答'},{id:'discuss',label:'合作讨论',hint:'一起讨论'}],
  mode:'auto',joint_members:[],project:'C:/example',projects:[{id:'p',name:'示例项目',folder:'C:/example'}],
  power_on:false,lanes:['界面','资料'],progress:{},seq:0});
let fake=fresh('demo'), denyPower=false, noteRev=1, notes=[];
window.fetch = async (url, options={}) => {
  const path=new URL(url,location.href).pathname,body=options.body?JSON.parse(options.body):{};
  requests.push({path,body});let data={};
  if(path==='/api/state')data=fake;
  if(path==='/api/messages')data=[{id:7,member:null,text:'测试存档原话',created:'2026-12-06 10:00'}];
  if(path==='/api/files')data={items:[],before:null};
  if(path==='/api/do/dashboard')data={span:body.span,space:fake.space.name,totals:{together:2,chars:42,messages:3,remembered:1,span_chars:42,span_messages:3},members:[],buckets:[]};
  if(path==='/api/notices')data=[];
  if(path==='/api/do/preview')data={line:'将发给：GPT',parts:{names:['GPT'],how:'',why:'按窗口回答方式'}};
  if(path==='/api/do/progress')data=fake.progress;
  if(path==='/api/do/power_all') {
    if(denyPower)return new Response(JSON.stringify({error:'测试拒绝'}),{status:500});
    fake.power_on=body.on;
  }
  if(path==='/api/do/enable') {fake.members.find(m=>m.id===body.member).enabled=body.on;}
  if(path==='/api/do/creation')data={};
  if(path==='/api/do/space') {fake=fresh(body.id||'demo');data=fake;}
  if(path==='/api/do/notepad') {
    if(body.op==='add'){notes.unshift({id:'n'+noteRev,text:body.text,images:[],at:'12-06 10:00'});noteRev++;}
    data={rev:noteRev,notes};
  }
  if(path==='/api/yard/automation')data={paused:false};
  return Response.json(data);
};
(async()=>{
  let checks=0;const check=(ok,why)=>{checks++;if(!ok)throw Error(why);};
  const visible=el=>el.checkVisibility();
  const reach=(el,why)=>{const r=el.getBoundingClientRect(),hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
    check(r.width>0&&r.height>0&&r.left>=0&&r.right<=innerWidth+1&&r.top>=0&&r.bottom<=innerHeight+1,why+' 超出窗口 '+JSON.stringify(r));
    check(el===hit||el.contains(hit),why+' 被遮挡 '+hit?.id);};
  localStorage.clear();I18N.set('zh');S=fake;wire();await showSpace(S);await openDraft(S.space.id);await loadThread();await loadHomePause();
  const ensureSidebar=()=>{if(!visible($('sidebar')))$('sidebarToggle').click();};
  const closeSidebar=()=>{if($('sidebar').classList.contains('mobile-open'))$('closeSidebar').click();};
  for(const theme of ['light','dark']) {
    applyTheme(theme);await frame();
    check(document.documentElement.dataset.theme===theme,'主题没有应用');
    check($('statsBtn').closest('.side-foot'),'统计不是左下现有入口');
    check($('project').parentElement.classList.contains('mode-row')&&$('mode').nextElementSibling.id==='project','权限不在自动右边');
    check($('powerBtn').getAttribute('role')==='switch'&&$('powerBtn').getAttribute('aria-checked')==='false','权限初始状态不真实');
    check($('stopAll').textContent==='全部停止'&&$('stopAll').title.includes('不是可恢复'),'停止伪装成暂停');
    ensureSidebar();reach($('workTab'),'工作分类');reach($('lifeTab'),'聊天分类');reach($('newSpace'),'新建空间');
    rooms[1].news=3;rooms[1].working=true;rooms[2].unread=2;rooms[3].unread=4;renderSide();
    check(visible($('lifeUnread'))&&$('lifeUnread').textContent==='6','工作分类看不到聊天未读合计');
    check(visible($('workNews'))&&$('workNews').textContent==='3'&&visible($('workRunning')),'工作新消息盖掉了持续工作状态');
    $('lifeTab').click();
    check(visible($('workNews'))&&visible($('workRunning')),'聊天分类看不到另一类的持续状态');
    check($('workTab').getAttribute('aria-label')==='工作：3 条新消息，1 个工作区进行中','工作状态没有可访问文字');
    rooms[2].unread=120;renderSide();
    check($('lifeUnread').textContent==='99+'&&$('lifeTab').getAttribute('aria-label')==='聊天：124 条未读','大未读数没有封顶或丢失完整读数');
    I18N.set('en');await frame();
    check($('workTab').getAttribute('aria-label')==='Work: 3 new messages, 1 workspaces running'&&$('lifeTab').getAttribute('aria-label')==='Chats: 124 unread','分类状态漏英文');
    reach($('workTab'),'带提醒的英文工作分类');reach($('lifeTab'),'带提醒的英文聊天分类');
    for(const id of ['workTab','lifeTab'])check($(id).scrollWidth<=$(id).clientWidth,'分类提示挤出按钮 '+id);
    I18N.set('zh');await frame();
    attentionPrefs={...attentionPrefs,life_hidden:true};renderSide();
    check($('lifeTab').hidden&&$('lifeUnread').hidden&&$('lifeUnread').textContent===''&&$('lifeTab').getAttribute('aria-label')==='聊天：0 条未读','隐藏陪伴区仍泄露提醒');
    attentionPrefs={...attentionPrefs,life_hidden:false};renderSide();
    check(!$('lifeTab').hidden&&$('lifeUnread').textContent==='99+','取消隐藏未恢复未读');
    rooms[1].news=0;rooms[1].working=false;rooms[2].unread=0;rooms[3].unread=0;renderSide();
    check($('workNews').hidden&&$('workRunning').hidden&&$('lifeUnread').hidden,'状态清空后分类提醒没消失');
    $('lifeTab').click();check($('spaces').dataset.kind==='life','聊天分类未打开');
    check([...document.querySelectorAll('#spaces .space.life')].filter(visible).length===2,'单聊和群聊未保留');
    check([...document.querySelectorAll('#spaces .space:not(.life)')].every(b=>!visible(b)),'工作空间没有过滤');
    $('workTab').click();check([...document.querySelectorAll('#spaces .space:not(.life)')].filter(visible).length===2,'工作空间未恢复');
    check(document.querySelectorAll('#spaces .lane-row').length===2,'子会话层级丢失');
    $('newSpaceMenu').open=true;
    for(const kind of ['work','life'])reach(document.querySelector('[data-new-space="'+kind+'"]'),'新建 '+kind);
    $('newSpaceMenu').open=false;
    check($('members').querySelectorAll('.member').length===4,'实际成员人数丢失');
    const toggle=$('members').querySelector('input');toggle.click();await wait(()=>!$('members').querySelector('input').disabled);
    check(requests.some(r=>r.path==='/api/do/enable'&&r.body.member==='gpt'&&r.body.on===false),'参与勾选未接原动作');
    closeSidebar();
    $('input').value='消息草稿不变';$('noteInput').value='记事本草稿不变';
    pending=[{id:91,name:'待发.txt',kind:'file'}];renderChips();
    const setPanels=async(notes,work)=>{
      if(($('notepadBtn').getAttribute('aria-expanded')==='true')!==notes)$('notepadBtn').click();
      if(($('workProgressBtn').getAttribute('aria-expanded')==='true')!==work)$('workProgressBtn').click();
      await frame();
      check($('notepad').hidden===!notes,'记事本开关错');check($('progressScroll').hidden===!work,'进度开关错');
      check($('progressPanel').hidden===(!notes&&!work),'右栏显隐错');
      check($('input').value==='消息草稿不变'&&$('noteInput').value==='记事本草稿不变'&&pending[0].id===91,'切栏丢草稿或附件');
      check(document.documentElement.scrollWidth<=innerWidth,'页面横向溢出');reach($('send'),'发送');
      if(notes){reach($('noteAdd'),'记下');reach($('notePick'),'放截图');}
      for(const id of ['notepadBtn','historyBtn','stopAll','workProgressBtn','searchBtn'])reach($(id),id);
    };
    await setPanels(true,true);
    const bothWidth=$('main').getBoundingClientRect().width;
    check($('progressScroll').getBoundingClientRect().top<$('notepad').getBoundingClientRect().top,'不是进度在上记事本在下');
    await setPanels(true,false);
    check($('progressPanel').classList.contains('notes-only'),'只开记事本没占满');
    await setPanels(false,false);
    if(innerWidth>1100)check($('main').getBoundingClientRect().width>bothWidth+290,'关右栏没有归还宽度');
    await setPanels(false,true);
    check($('progressPanel').classList.contains('work-only'),'只开进度没占满');
    await setPanels(true,true);
    ProgressUI.setState(S);check(!$('notepad').hidden&&!$('progressScroll').hidden,'刷新状态丢独立开关');
    $('closeProgress').click();check(!$('notepad').hidden&&$('progressScroll').hidden,'关闭进度误关记事本');
    check(document.activeElement===$('workProgressBtn'),'关闭进度焦点没归还');
    $('closeNotepad').click();check($('progressPanel').hidden,'关闭记事本留下空栏');
    check(document.activeElement===$('notepadBtn'),'关闭记事本焦点没归还');
    $('notepadBtn').click();$('workProgressBtn').click();
    check($('progressToggle').textContent==='收起整个右栏'&&$('progressToggle').title==='收起整个右栏','整栏收起按钮仍冒充只收进度');
    $('progressToggle').click();
    check($('progressPanel').hidden&&$('notepad').hidden&&$('progressScroll').hidden&&$('progressToggle').textContent==='展开整个右栏','整栏收起动作与文案不符');
    $('notepadBtn').click();$('workProgressBtn').click();
  }
  $('powerBtn').click();await wait(()=>$('dialog').querySelector('#yes'));
  const countPower=()=>requests.filter(r=>r.path==='/api/do/power_all').length;
  check(countPower()===0,'权限确认前就发请求');
  $('dialog').querySelector('[data-close]').click();await frame();check(countPower()===0,'取消权限仍发请求');
  $('powerBtn').click();await wait(()=>$('dialog').querySelector('#yes'));
  $('dialog').querySelector('#yes').click();await wait(()=>fake.power_on&&$('powerBtn').getAttribute('aria-checked')==='true');
  check(requests.some(r=>r.path==='/api/do/power_all'&&r.body.on&&r.body.space==='demo'),'权限没接原动作或跨空间');
  $('powerBtn').click();await wait(()=>!fake.power_on&&$('powerBtn').getAttribute('aria-checked')==='false');
  denyPower=true;$('powerBtn').click();await wait(()=>$('dialog').querySelector('#yes'));$('dialog').querySelector('#yes').click();
  await wait(()=>$('toast').textContent==='测试拒绝');await frame();check($('powerBtn').getAttribute('aria-checked')==='false','权限失败伪装打开');denyPower=false;
  $('stopAll').click();await frame();check(requests.some(r=>r.path==='/api/do/stop'),'全部停止未接原动作');
  histView='files';$('searchBtn').click();await wait(()=>!$('drawer').hidden&&document.activeElement===$('histSearch'));
  check(histView==='all'&&!$('histSearch').parentElement.hidden,'搜索被文件视图困住');
  check($('histList').textContent.includes('测试存档原话'),'历史存档没加载');reach($('closeDrawer'),'关闭历史');$('closeDrawer').click();
  document.dispatchEvent(new KeyboardEvent('keydown',{key:'f',ctrlKey:true,bubbles:true,cancelable:true}));
  await wait(()=>!$('drawer').hidden&&document.activeElement===$('histSearch'));check(true,'Ctrl F 搜索可用');
  for(const [key,modifier] of [['f','ctrlKey'],['F','ctrlKey'],['f','metaKey']]){
    $('histFiles').click();await wait(()=>histView==='files'&&$('histSearch').parentElement.hidden);
    check($('histFiles').getAttribute('aria-pressed')==='true','没有实际进入文件历史页');
    $('histSearch').value='保留搜索词';
    const event=new KeyboardEvent('keydown',{key,[modifier]:true,bubbles:true,cancelable:true});document.dispatchEvent(event);
    await wait(()=>histView==='all'&&!$('histSearch').parentElement.hidden&&document.activeElement===$('histSearch'));
    check(event.defaultPrevented&&$('histView').value==='all'&&$('histFiles').getAttribute('aria-pressed')==='false','文件页快捷键没有切回全部聊天');
    check($('histSearch').value==='保留搜索词'&&$('histSearch').selectionEnd===5,'快捷键丢掉搜索词或没选中');
  }
  $('closeDrawer').click();
  ensureSidebar();$('statsBtn').click();await wait(()=>!$('modal').hidden&&$('dialog').querySelector('[data-span]'));
  check(requests.some(r=>r.path==='/api/do/dashboard'&&r.body.space==='demo'),'左下统计没有接原统计动作');
  check($('dialog').textContent.includes('统计 · 产品讨论'),'统计页没有正确打开');
  const modalFind=new KeyboardEvent('keydown',{key:'f',ctrlKey:true,bubbles:true,cancelable:true});document.dispatchEvent(modalFind);
  check(!modalFind.defaultPrevented&&$('drawer').hidden,'弹窗里 Ctrl F 被聊天搜索抢走');
  $('dialog').querySelector('[data-close]').click();closeSidebar();
  if(innerWidth<=560){$('sidebarToggle').click();reach($('statsBtn'),'移动端统计');
    document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));check(!$('sidebar').classList.contains('mobile-open')&&document.activeElement===$('sidebarToggle'),'移动导航 Escape 或焦点失效');}
  rooms[0].news=1;rooms[0].working=true;rooms[2].unread=2;rooms[3].unread=4;
  for(const id of ['single','group']){
    fake=fresh(id);await showSpace(fake);await frame();
    ensureSidebar();
    check(visible($('workRunning'))&&$('workNews').textContent==='1','进入真实聊天空间后工作区提醒丢失');
    check($('lifeUnread').textContent===(id==='single'?'4':'2'),'聊天分类把当前已打开会话也计为未读');
    closeSidebar();
    check($('spaces').dataset.kind==='life','切到聊天没有同步导航');
    check($('stopAll').title==='停止当前聊天的回答和任务；不是可恢复的暂停','陪伴停止提示仍写工作区');
    $('stopAll').click();await frame();check(requests.filter(r=>r.path==='/api/do/stop').at(-1).body.space===id,'陪伴停止没有作用于当前聊天');
    I18N.set('en');await frame();check($('stopAll').title==='Stop replies and tasks in this chat; this is not a resumable pause','陪伴停止提示漏英文');I18N.set('zh');await frame();
    check($('workProgressBtn').hidden&&$('progressScroll').hidden,'陪伴区露出工作进度');
    check(!visible($('project'))&&!visible($('mode')),'陪伴区露出权限/工作模式');
    check(!$('notepad').hidden&&$('noteInput').value==='记事本草稿不变','陪伴区丢记事本');
    check($('monthlyReviewMenu').hidden===(id!=='single'),'单聊每月变化入口错');
    check(!$('newGroup').hidden,'群聊入口丢失');reach($('send'),'聊天发送');
  }
  rooms[0].news=0;rooms[0].working=false;rooms[2].unread=0;rooms[3].unread=0;
  fake=fresh('demo');await showSpace(fake);await frame();check(!$('progressScroll').hidden,'返回工作丢进度');
  check($('stopAll').title==='停止当前工作区的回答和任务；不是可恢复的暂停','切回工作区停止提示没恢复');
  for(const n of [1,2,3,4]){S.members=people.slice(0,n);renderSide();check($('members').querySelectorAll('.member').length===n,'人数不是动态 '+n);}
  I18N.set('en');await frame();
  check($('notepadBtn').textContent==='Notepad'&&$('workProgressBtn').firstChild.textContent==='Work progress','新增入口漏英文');
  check($('progressToggle').textContent==='Hide the right column'&&$('progressToggle').title==='Hide the right column','整栏按钮漏英文');
  I18N.set('zh');await frame();
  check(!failures.length,'脚本错误 '+failures.join(';'));
  return {ok:true,checks};
})().catch(e=>({ok:false,error:e.stack})).then(r=>realFetch('/result',{method:'POST',body:JSON.stringify(r)}));
</script>'''

if __name__ == '__main__':
    unittest.main()
