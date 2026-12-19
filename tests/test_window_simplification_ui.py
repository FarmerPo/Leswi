"""Eight simplifications: real UI modules in Edge, synthetic state and action responses only.

The existing HTTP progress suite still tests real stop/undo/interjection handling. This suite checks
folded visibility, keyboard-accessible controls, stale previews, safe project labels and meter states.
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


class WindowSimplificationTests(unittest.TestCase):
    def test_simplification_at_three_widths(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行界面精简检查')
        with tempfile.TemporaryDirectory(prefix='leswi-simplification-') as folder:
            root = Path(folder)
            with patch.object(actions, 'CHECK', CHECK):
                actions.prepare(root)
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
                for width in (1440, 800, 640):
                    with self.subTest(width=width), (root / f'edge-{width}.log').open('wb') as log:
                        finished.clear()
                        process = subprocess.Popen([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                            '--disable-background-networking', f'--window-size={width},960',
                            '--user-data-dir=' + str(root / f'profile-{width}'),
                            f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                        try:
                            self.assertTrue(finished.wait(50), '界面精简检查未回传结果')
                            self.assertTrue(results[-1].get('ok'), results[-1])
                            self.assertGreaterEqual(results[-1]['checks'], 70)
                            print('SIMPLIFICATION_OK:', width, results[-1]['checks'], 'browser assertions')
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
const wait = async fn => { for(let i=0;i<300;i++){if(fn())return;await new Promise(r=>setTimeout(r,10));}throw Error('等待超时 / '+failures.join(';')); };
const frame = () => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
const fresh = () => ({space:{id:'demo',name:'精简示例'},spaces:[{id:'demo',name:'精简示例'}],
  members:[{id:'gpt',label:'GPT',enabled:true,ok:true},{id:'claude',label:'Claude',enabled:true,ok:true}],avatar_members:[],
  modes:[{id:'auto',label:'自动',hint:'按你的话判断谁来答'},{id:'discuss',label:'合作讨论',hint:'先选成员，再轮流说，每位说一次'}], mode:'auto',joint_members:['gpt'],
  life:false,project:null,projects:[{id:'p',name:'设置',folder:'C:/example'},{id:'q',name:'第二项目',folder:'C:/another'}],power_on:true,progress:{},seq:0});
let fake = fresh(), slowPreview = null;
window.fetch = async (url, options={}) => {
  const path = new URL(url,location.href).pathname, body = options.body ? JSON.parse(options.body) : {};
  requests.push({path,body}); let data={};
  if(path==='/api/state') data=fake;
  if(path==='/api/do/preview') {
    if(slowPreview) await slowPreview;
    const name=body.text.includes('@Claude')?'Claude':body.talking_to==='gpt'?'GPT':body.talking_to==='claude'?'Claude':'GPT';
    data={line:'将发给：'+name+'（按窗口的回答方式）',parts:{names:[name],how:'',why:'按窗口的回答方式'}};
  }
  if(path==='/api/do/project') { fake.project=body.do==='clear'?null:fake.projects.find(p=>p.id===body.id).folder;data={project:fake.project,projects:fake.projects}; }
  if(path==='/api/do/discussion_members') {
    fake.joint_members=body.members;
    data={joint_members:body.members,discussion:{members:body.members,...(body.since ? {since:body.since} : {})}};
  }
  if(path==='/api/do/discussion_exit') data={ok:true,mode:'auto'};
  if(path==='/api/do/send') data={pick_discussion:true};
  if(path==='/api/do/progress') data=S.progress||{};
  return new Response(JSON.stringify(data));
};
(async()=>{
  let checks=0; const check=(ok,why)=>{checks++;if(!ok)throw Error(why);};
  const visible=id=>$(id).checkVisibility();
  const reachable=(el,why)=>{const r=el.getBoundingClientRect();const hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);check(r.width>0&&r.height>0&&r.right<=innerWidth+1&&r.left>=0&&r.bottom<=innerHeight&&r.top>=0,why+' 超出窗口');check(hit===el||el.contains(hit),why+' 被遮挡：'+hit?.id);};
  try {
    I18N.set('zh');S=fake;wire();await showSpace(S);laneSpace='demo';draftSpace='demo';
    await wait(()=>$('sendTo').textContent.includes('将发给：GPT'));await frame();
    // Real input events must keep the confirmed recipient, including while the new preview is in flight.
    let finishTypingPreview;slowPreview=new Promise(r=>finishTypingPreview=r);
    const recipientBeforeTyping=$('sendTo').innerHTML;
    for(const text of ['@Claude','@Claude 请','@Claude 请回答']) {
      $('input').value=text;$('input').dispatchEvent(new Event('input',{bubbles:true}));
      check($('sendTo').innerHTML===recipientBeforeTyping&&!$('sendTo').textContent.includes('正在确认收件人'),'同一栏打字时收件人被清空或闪成确认中');
      await new Promise(r=>setTimeout(r,30));
    }
    await wait(()=>requests.some(r=>r.path==='/api/do/preview'&&r.body.text==='@Claude 请回答'));
    check($('sendTo').innerHTML===recipientBeforeTyping,'等待新预览时丢失已确认的收件人');
    finishTypingPreview();slowPreview=null;
    await wait(()=>$('sendTo').textContent.includes('将发给：Claude'));
    check($('sendTo').textContent.includes('将发给：Claude'),'新收件人结果没有替换旧结果');
    $('input').value='';$('input').dispatchEvent(new Event('input',{bubbles:true}));
    check($('sendTo').textContent.includes('Claude'),'删除输入时也应保留上次确认结果');
    await wait(()=>$('sendTo').textContent.includes('将发给：GPT'));
    // User 2026-11-27: mode and project are two bordered pills beside +, showing their current value.
    check(!$('composerOptions')&&!$('composerSummary'),'旧的消息选项折叠仍在');
    for(const id of ['mode','projectBtn']) {
      check(visible(id),id+' 没有直接露在输入框下');reachable($(id),id);
      // No project chosen yet draws the project pill dashed; still a bordered pill.
      check(['solid','dashed'].includes(getComputedStyle($(id)).borderTopStyle)&&parseFloat(getComputedStyle($(id)).borderTopLeftRadius)>=10,id+' 不是带边框的胶囊');
    }
    check($('mode').selectedOptions[0].textContent==='自动','模式胶囊没写当前值');
    check($('projectBtn').textContent==='未选项目','项目入口被写成聊天模式');
    check(getComputedStyle($('projectBtn'),'::after').content.includes('▾'),'项目胶囊没有下拉记号');
    check(!visible('discussionEdit'),'discussionEdit 仍在默认界面铺开');
    check(!$('jointBtn'),'旧的合作按钮仍在');
    check(visible('sendTo')&&$('sendTo').closest('#composer'),'收件人不在输入框里');
    check($('talking').hidden&&$('talking').textContent==='','旧收件人横条仍显示');
    check($('input').placeholder==='输入消息…','占位符仍重复说发给谁');
    check(!document.querySelector('.hint').checkVisibility(),'快捷键提示仍常驻');
    check($('send').title.includes('Shift+Enter')&&$('input').title.includes('Enter'),'悬停帮助丢失');
    check($('powerBtn').textContent==='最大权限：开'&&visible('powerBtn'),'最大权限标签丢失');
    check($('progressCounts').hidden&&$('progressCounts').textContent==='','空计数没有消失');
    check(!$('progressToggle').textContent.includes('进行中'),'空进行中仍显示');
    check($('progressTodayBox').hidden&&$('progressDetails').hidden,'空任务没有消失');
    check($('progressMembers').textContent===''&&!document.querySelector('[data-idle]'),'右栏空闲占位仍显示');
    check(visible('noteInput')&&visible('noteAdd'),'空闲时记事本被藏掉');
    const pinned=why=>check(Math.abs($('notepad').getBoundingClientRect().bottom-$('progressBody').getBoundingClientRect().bottom)<1,why+'记事本没有贴住右栏底部');
    pinned('空闲时');
    check($('progressWaitBox').hidden,'空的等你处理仍显示');
    $('noteInput').value='轮询也不能改掉的记事本草稿';
    $('input').value='还没发出的消息';pending=[{id:91,name:'待发附件.txt',kind:'file'}];renderChips();

    $('mode').value='discuss';$('mode').dispatchEvent(new Event('change',{bubbles:true}));
    await wait(()=>$('discussionSave'));check($('mode').selectedOptions[0].textContent==='合作讨论','改过的回答方式没有显示');
    check(requests.some(r=>r.path==='/api/do/mode'&&r.body.mode==='discuss'&&r.body.space==='demo'),'回答方式未按空间保存');
    const checked=()=>[...$('dialog').querySelectorAll('input:checked')].map(i=>i.value);
    check(checked().join(',')==='gpt'&&$('discussionSave').textContent==='开始','这次开始没有预选上次的人');
    $('dialog').querySelector('input[value="claude"]').click();$('discussionSave').click();
    await wait(()=>$('modal').hidden);
    check(S.discussions[''].members.join(',')==='gpt,claude','选人顺序没有保存');
    check($('discussionEdit').hidden,'还没发送议题就显示在讨论中');
    check(visible('discussionMode')&&$('discussionModeLabel').textContent==='合作讨论'
      &&getComputedStyle($('discussionMode')).borderTopStyle==='solid','选择合作讨论后没有常驻边框和标签');
    check($('input').placeholder==='输入议题，开始合作讨论…','开始前没有输入议题的提示');
    reachable($('discussionExit'),'退出合作讨论');
    $('projectBtn').click();check(!$('projectPanel').hidden,'项目清单打不开');reachable($('projectPanel').querySelector('[data-pick="p"]'),'选项目');
    $('projectPanel').querySelector('[data-pick="p"]').click();await wait(()=>S.project==='C:/example'&&$('projectBtn').textContent.includes('项目：设置'));
    check($('projectBtn').textContent.includes('项目：设置'),'当前项目不可见');
    check(requests.some(r=>r.path==='/api/do/project'&&r.body.id==='p'),'项目没有保存');
    check($('projectBtn').title.includes('C:/example'),'项目标签截短后无法悬停核对完整路径');
    onEvent('discussion',{lane:'',state:{since:12,members:['gpt','claude']}});
    check(visible('discussionEdit')&&$('discussionEdit').textContent.includes('合作讨论中：GPT、Claude'),'讨论成员没显示');
    check(visible('discussionMode')&&$('input').placeholder==='补充讨论，下一位成员会看到…','打字时没有保留讨论模式和提示');
    $('discussionEdit').click();
    $('dialog').querySelector('input[value="claude"]').click();$('discussionSave').click();
    await wait(()=>$('modal').hidden);
    check($('discussionEdit').textContent.endsWith('GPT')&&requests.some(r=>r.body.since===12),'改过的讨论成员没有保存或没有显示');
    onEvent('discussion',{lane:'',state:null});
    check($('discussionEdit').hidden,'结束后仍显示讨论中');
    await send();
    await wait(()=>$('discussionSave'));
    check(checked().join(',')==='gpt'&&$('input').value==='还没发出的消息'&&pending[0].id===91,'重新选人时丢了默认成员或原草稿');
    $('dialog').querySelector('[data-close]').click();
    onEvent('discussion',{lane:'',state:{since:13,members:['gpt'],concluding:true},mode:'discuss'});
    check(visible('discussionMode')&&$('input').placeholder==='正在整理讨论结论…','写结论时提前退出了讨论');
    onEvent('discussion',{lane:'',state:null,mode:'auto'});
    check(!visible('discussionMode')&&$('mode').value==='auto'&&$('input').placeholder==='输入消息…','讨论结束没有恢复自动');
    onEvent('discussion',{lane:'',state:{since:14,members:['gpt']},mode:'discuss'});
    $('discussionExit').click();await wait(()=>!visible('discussionMode'));
    check(requests.some(r=>r.path==='/api/do/discussion_exit'&&r.body.lane===''&&r.body.since===14),'退出没有指定当前讨论');
    check($('input').value==='还没发出的消息'&&pending[0].id===91,'退出讨论时丢了草稿或附件');
    $('projectBtn').click();check(!$('projectPanel').hidden,'项目清单打不开');
    $('projectPanel').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));await frame();
    check($('projectPanel').hidden&&document.activeElement===$('projectBtn'),'Esc 没关闭项目清单并恢复焦点');
    check(visible('projectBtn')&&$('projectBtn').textContent.includes('设置'),'关闭后当前项目消失');
    reachable($('send'),'发送键');
    $('projectBtn').click();await frame();$('input').click();check($('projectPanel').hidden,'外面点击不能关闭项目清单');

    S.talking_to={member:'gpt',label:'GPT'};renderTalking();
    check($('sendTo').textContent.includes('GPT')&&$('stopTalking'),'更换跟随对象时没有立即更新收件人');
    await wait(()=>$('sendTo').textContent.includes('GPT')&&$('stopTalking'));
    check($('talking').hidden&&!$('input').placeholder.includes('GPT'),'跟随收件人提示重复');
    check($('sendTo').querySelectorAll('#stopTalking').length===1,'取消跟随入口重复或丢失');
    $('input').value='@Claude 请回答';previewSoon();await wait(()=>$('sendTo').textContent.includes('Claude'));
    check($('sendTo').title.includes('按窗口的回答方式'),'收件人依据没有留在悬停提示里');
    check($('sendTo').querySelector('.send-reason').hidden,'收件人依据仍铺在一行上');
    renderRecipient({line:'将发给：很长的名字（按窗口的回答方式）',parts:{names:['非常长的自定义成员名字'.repeat(40)],how:'',why:'按窗口的回答方式'}});await frame();
    check($('sendTo').querySelector('.recipient-text').scrollWidth>$('sendTo').querySelector('.recipient-text').clientWidth,'长收件人没有截短');
    reachable($('stopTalking'),'长收件人的取消跟随键');
    $('stopTalking').click();await wait(()=>!S.talking_to);
    check(requests.some(r=>r.path==='/api/do/stop_talking'&&r.body.lane===''&&r.body.space==='demo'),'取消跟随没有指定原空间和栏');
    check(!$('stopTalking'),'取消跟随后按钮没有消失');
    let release;slowPreview=new Promise(r=>release=r);$('input').value='@Claude 旧栏';previewSoon();
    // A polling request may arrive after this preview while its response is held.
    await wait(()=>requests.some(r=>r.path==='/api/do/preview'&&r.body.text==='@Claude 旧栏'&&r.body.lane===''));
    lane='新栏';S.lane_talking_to={'新栏':{member:'gpt',label:'GPT'}};renderTalking();
    check($('sendTo').textContent.includes('GPT')&&!$('sendTo').textContent.includes('Claude'),'切栏后还留着旧收件人');
    release();slowPreview=null;await frame();check(!$('sendTo').textContent.includes('Claude'),'旧预览覆盖了新栏');
    $('input').value='';lane='无跟随栏';renderTalking();
    check($('sendTo').textContent.includes('正在确认收件人')&&!$('sendTo').textContent.includes('GPT')&&!$('stopTalking'),'切到无跟随栏时旧收件人没有立即消失');
    await wait(()=>$('sendTo').textContent.includes('将发给：GPT'));
    S.space={id:'other-demo',name:'另一个空间'};renderTalking();
    check($('sendTo').textContent.includes('正在确认收件人')&&!$('sendTo').textContent.includes('GPT'),'切换空间时旧收件人没有立即消失');
    S.space=fresh().space;lane='新栏';renderTalking();
    clearTimeout(previewTimer);

    ProgressUI.taskStarting({execution:'warming',member:'claude',lane:'新栏',task:'准备检查'});await frame();
    const warming=document.querySelector('[data-execution="warming"]');
    check(warming?.querySelector('.progress-segments')?.children.length===4&&!warming.querySelector('.progress-segments .active,.progress-segments .done'),'刚派出时应显示四个空格，不应编造进度');
    const warmingHeight=warming.getBoundingClientRect().height;
    ProgressUI.taskStarted('warming');
    check(document.querySelector('[data-execution="warming"] .progress-segments')?.children.length===4,'开始调用时四格消失');
    check(Math.abs(document.querySelector('[data-execution="warming"]').getBoundingClientRect().height-warmingHeight)<1,'开始调用时卡片跳高');
    ProgressUI.taskFreed({execution:'warming'});
    const run={id:'work-1',member:'gpt',kind:'work',ended:null,started:Date.now()/1000-30,updated:Date.now()/1000,
      seconds:30,phase_seconds:10,inactive_seconds:0,title:'这是一条非常长的任务名称，查看全文请展开。'.repeat(10),task:'必须完整保留的任务正文',
      why:'用户要求检查',activity:'正在读：app.js',activity_parts:[{say:'正在读：',names:['app.js']}],phase:'了解情况',said:'已经开始核对',
      status:'进行中',task_status:'进行中',activities:[],segments:[{name:'分析',state:'进行中'},{name:'生成',state:'未发生'},{name:'检查',state:'未发生'},{name:'交付',state:'未发生'}],observed_files:[],tests:[],unverified:[],round:1,pulse:null,
      metadata:{relay:['r',0]}};
    const busy={member:'gpt',label:'GPT',busy:true,lane:'新栏',execution:run};
    S.progress={members:[busy,{member:'claude',label:'Claude',busy:false}],executions:[run],relay:{runs:{r:{steps:[{id:'a',member:'gpt',status:'进行中'},{id:'b',member:'claude',status:'等待',needs:['a']}]}}}};
    ProgressUI.setState(S);await frame();
    const card=()=>document.querySelector('[data-execution="work-1"]');
    check(card()&&!card().classList.contains('open'),'进度卡默认没有收起');
    check(!card().querySelector('.progress-more').checkVisibility(),'进度正文仍常驻');
    pinned('工作时');
    check(card().querySelector('.progress-step').textContent==='分析','当前步骤不见了');
    check(card().querySelector('.progress-leg').textContent==='第 1/2 棒','第几棒没有并到进度行');
    // The former one-line height assertion is superseded by the user's always-visible four-stage row.
    const stages=()=>card().querySelector('.progress-segments');
    check(stages().checkVisibility(),'收起进度卡时四段进度没有显示');
    check([...stages().querySelectorAll('small')].map(e=>e.textContent).join('/')==='分析/生成/检查/交付','四段名称不完整');
    for(const el of stages().querySelectorAll('small'))reachable(el,'收起时四段文字');
    check(stages().querySelectorAll('.active').length===1&&stages().querySelector('.active small').textContent==='分析','收起时当前段标错');
    check(stages().querySelectorAll('.done').length===0,'没做过的阶段被填满');
    const toolbar=(c,why,aligned=true)=>{
      const meta=c.querySelector('.progress-meta'),metrics=c.querySelector('.progress-metrics'),actions=c.querySelector('.progress-actions');
      check(meta?.checkVisibility()&&metrics?.checkVisibility()&&actions?.checkVisibility(),why+' 计时/位置/操作未常驻');
      check(c.querySelector('.progress-time').checkVisibility()&&c.querySelector('.progress-location').checkVisibility(),why+' 计时或位置被隐藏');
      check(!c.querySelector('header [data-stop],header [data-interject],.progress-more [data-stop],.progress-more [data-interject],.progress-doing button'),why+' 旧位置仍留着按钮');
      for(const selector of ['[data-stop]','[data-interject]']){
        check(c.querySelectorAll(selector).length===1,why+' 按钮缺失或重复 '+selector);
        check(c.querySelector(selector).dataset[selector==='[data-stop]'?'stop':'interject']===c.dataset.execution,why+' 按钮指向其他执行');
        reachable(c.querySelector(selector),why+selector);
      }
      const a=actions.getBoundingClientRect(),m=metrics.getBoundingClientRect(),r=meta.getBoundingClientRect();
      check(Math.abs(a.right-r.right)<1,why+' 按钮没有靠右');
      if(aligned)check(Math.abs((a.top+a.bottom-m.top-m.bottom)/2)<1&&m.right<=a.left,why+' 按钮与计时/位置没有同排垂直居中');
      check(c.scrollWidth<=c.clientWidth+1,why+' 卡片内容溢出');
    };
    check(card().querySelector('.progress-time').textContent.includes('30'),'收起时没有显示真实计时');
    check(card().querySelector('.progress-location').textContent==='新栏','收起时位置没有显示');
    toolbar(card(),'收起时');
    card().querySelector('[data-interject]').focus();ProgressUI.setState(S);
    check(document.activeElement===card().querySelector('[data-interject]'),'轮询丢失插话键的键盘焦点');
    const previousLaneTitles=S.lane_titles,longLane='很长的附栏名称'.repeat(30);
    S.lane_titles={...S.lane_titles,'新栏':longLane};ProgressUI.setState(S);await frame();
    toolbar(card(),'长附栏名时');
    const laneLabel=card().querySelector('.progress-location');
    check(laneLabel.textContent===longLane&&laneLabel.title===longLane&&laneLabel.scrollWidth>laneLabel.clientWidth,'长位置未截短或无法悬停查看全文');
    S.lane_titles=previousLaneTitles;ProgressUI.setState(S);await frame();
    const longTitleWidth=card().querySelector('.progress-title').getBoundingClientRect().width;
    card().querySelector('[data-interject]').click();
    check(card().dataset.card==='gpt'&&document.activeElement===card().querySelector('.interjection textarea'),'收起时插话未选中对应成员或未聚焦输入框');
    check(!card().classList.contains('open'),'插话意外展开详情');
    card().querySelector('[data-interject-cancel]').click();
    check(!$('progressDetails').open&&$('progressRelay').closest('#progressDetails'),'交接没有合并收起');
    check(!$('progressBody').querySelector('[data-idle]'),'右栏仍重复列空闲成员');
    const button=card().querySelector('.progress-expand');button.focus();button.click();
    check(card().classList.contains('open')&&card().querySelector('.progress-more').checkVisibility(),'点不开详情');
    check(card().querySelector('.progress-full').textContent===run.task,'任务全文丢失');
    check(button.getAttribute('aria-expanded')==='true','展开状态未告知辅助设备');
    check(card().querySelectorAll('.progress-segments').length===1,'展开后四段重复出现');
    toolbar(card(),'展开时');
    run.phase='动手改';run.segments[0].state='完成';run.segments[1].state='进行中';ProgressUI.setState(S);
    check(stages().querySelector('.done small').textContent==='分析'&&stages().querySelector('.active small').textContent==='生成','新阶段没有跟记录更新');
    run.phase='测试';run.segments[1].state='完成';run.segments[2].state='进行中';ProgressUI.setState(S);
    check(stages().querySelectorAll('.done').length===2&&stages().querySelector('.active small').textContent==='检查','检查阶段不正确');
    run.phase='写汇报';run.segments[2].state='完成';run.segments[3].state='进行中';ProgressUI.setState(S);
    check(stages().querySelectorAll('.done').length===3&&stages().querySelector('.active small').textContent==='交付','交付阶段不正确');
    run.phase='动手改';run.segments[1].state='进行中';run.segments[2].state='未发生';run.segments[3].state='未发生';ProgressUI.setState(S);
    check(![...stages().querySelectorAll('.done small')].some(e=>e.textContent==='检查'),'再次修改后旧测试仍然填满');
    ProgressUI.setState(S);check(card().classList.contains('open'),'轮询把详情关了');
    check(document.activeElement===card().querySelector('.progress-expand'),'轮询丢失键盘焦点');
    card().querySelector('.progress-expand').click();card().querySelector('[data-stop]').click();await frame();
    check(requests.some(r=>r.path==='/api/do/progress_stop'&&r.body.execution==='work-1'),'停止指向了别轮');
    check(!card().classList.contains('open'),'点停止意外打开详情');
    run.stop_deadline=Date.now()/1000+5;ProgressUI.setState(S);await frame();
    check(/^立即停止（[0-5]）$/.test(card().querySelector('[data-stop]').textContent),'立即停止倒数文字丢失');
    const undo=card().querySelector('[data-stop-undo]');
    check(undo?.textContent==='撤销停止'&&undo.dataset.stopUndo===card().dataset.execution,'撤销停止按钮缺失或指向其他执行');
    reachable(undo,'撤销停止按钮');
    toolbar(card(),'撤销停止时',false);
    check(card().querySelector('.progress-title').getBoundingClientRect().width===longTitleWidth,'停止倒数挤占标题空间');
    I18N.set('en');await frame();toolbar(card(),'英文撤销停止时',false);I18N.set('zh');await frame();
    delete run.stop_deadline;run.status='正在停止';ProgressUI.setState(S);await frame();
    check(card().querySelector('[data-stop]').disabled&&card().querySelector('[data-stop]').textContent==='正在停止','正在停止状态没有保留');
    toolbar(card(),'正在停止时',false);
    run.status='进行中';ProgressUI.setState(S);
    for(const kind of [undefined,'chat']){
      onEvent('working',{execution:'chat-warming',member:'claude',lane:'',task:'普通聊天',...(kind?{kind}:{})});await frame();
      const pendingChat=()=>document.querySelector('[data-execution="chat-warming"]');
      check(pendingChat()?.querySelector('.progress-segments')?.children.length===4,'普通聊天刚派出应保留四格（包括 working 不带 kind）');
      check(!pendingChat().querySelector('.progress-segments .active,.progress-segments .done'),'刚派出的聊天编造了进度');
      toolbar(pendingChat(),'聊天刚派出时');
      const chatHeight=pendingChat().getBoundingClientRect().height;
      const chat={...run,id:'chat-warming',member:'claude',title:'普通聊天',kind:'chat',activities:[],segments:[],metadata:{}};
      S.progress.members.push({member:'claude',label:'Claude',busy:true,lane:'',execution:chat});
      ProgressUI.setState(S);await frame();
      check(pendingChat().querySelector('.progress-segments')?.children.length===4&&!pendingChat().querySelector('.progress-segments .active,.progress-segments .done'),'聊天无阶段数据时应始终保留四个空格');
      check(Math.abs(pendingChat().getBoundingClientRect().height-chatHeight)<1,'普通聊天从派出到拿到记录仍然跳高');
      check(pendingChat().querySelector('.progress-location').textContent==='主栏','主栏位置没有提到收起视图');
      chat.segments=[{name:'分析',state:'完成'},{name:'生成',state:'进行中'},{name:'检查',state:'未发生'},{name:'交付',state:'未发生'}];
      ProgressUI.setState(S);await frame();
      check(pendingChat().querySelector('.progress-segments .done small')?.textContent==='分析'&&pendingChat().querySelector('.progress-segments .active small')?.textContent==='生成','聊天有阶段记录时没有按实际填色');
      check(Math.abs(pendingChat().getBoundingClientRect().height-chatHeight)<1,'聊天阶段更新时卡片高度跳动');
      S.progress.members.pop();ProgressUI.taskFreed({execution:'chat-warming'});ProgressUI.setState(S);
    }
    $('progressDetails').open=true;ProgressUI.setState(S);check($('progressDetails').open,'轮询把合并详情关了');
    check($('noteInput').value==='轮询也不能改掉的记事本草稿'&&pending[0].id===91,'轮询丢了记事本或附件');
    $('progressDetails').open=false;

    quotaRows=[{member:'gpt',billing:'subscription',updated:Date.now()/1000,note:'示例额度',main:'p',windows:[{bucket:'p',minutes:300,used_percent:25,resets_at:Date.now()/1000+3600}]}];
    renderSide();const quota=()=>document.querySelector('[data-quota="gpt"]');
    check(!quota().hidden&&quota().querySelector('svg.quota-ring .quota-value')?.style.strokeDashoffset==='25','圆环剩余额度不正确');
    const ring=quota().querySelector('.quota-ring').getBoundingClientRect();
    check(ring.width>=18&&Math.abs(ring.width-ring.height)<0.5,'额度不是可见的圆环');
    check(quota().querySelector('.quota-detail').getBoundingClientRect().width<=1,'详细数字仍直接铺在左栏');
    check(/^剩 75% · .+ 重置$/.test(quota().title)&&!quota().title.includes('\n'),'悬停不是单行剩余比例和重置时间');
    check(!quota().title.includes('示例额度')&&!quota().title.includes('数据时间')&&!quota().title.includes('已用'),'悬停仍堆积详细说明');
    check(quota().getAttribute('aria-label').includes('剩 75%'),'圆环没有可访问的剩余数字');
    const normalStroke=getComputedStyle(quota().querySelector('.quota-value')).stroke;
    check(getComputedStyle(quota().querySelector('.quota-ring')).strokeWidth==='2px','圆环仍使用粗线');
    check(normalStroke==='rgba(76, 195, 138, 0.8)','深色主题正常圆环没有使用柔和绿色');
    check(getComputedStyle(quota().querySelector('.quota-track')).stroke==='rgba(237, 237, 237, 0.18)','深色主题底圈轮廓不够清楚');
    check(quotaCards(quotaRows).includes('示例额度')&&quotaCards(quotaRows).includes('已用 25%'),'完整统计丢失额度详情');
    check(quota().getBoundingClientRect().width<=40,'额度条没有缩小');
    const realStats=openStats;let statsOpened=0;openStats=()=>statsOpened++;quota().click();openStats=realStats;
    check(statsOpened===1,'额度条点击后不能看完整统计');
    for(const [used,low,red] of [[69,false,false],[70,true,false],[89,true,false],[90,true,true],[95,true,true]]) {
      quotaRows[0].windows[0].used_percent=used;renderMemberQuotas();
      check(quota().classList.contains('quota-low')===low&&quota().classList.contains('quota-warning')===red,'额度颜色阈值错误 '+used);
      const color=getComputedStyle(quota().querySelector('.quota-value')).stroke;
      check(color===(red?'rgb(239, 107, 111)':low?'rgb(226, 180, 95)':normalStroke),'额度颜色级别错误 '+used);
    }
    document.documentElement.dataset.theme='light';renderMemberQuotas();
    check(getComputedStyle(quota().querySelector('.quota-value')).stroke==='rgb(210, 63, 69)','浅色主题低额度颜色错误');
    quotaRows[0].windows[0].used_percent=70;renderMemberQuotas();
    check(getComputedStyle(quota().querySelector('.quota-value')).stroke==='rgb(138, 90, 18)','浅色主题琥珀色错误');
    quotaRows[0].windows[0].used_percent=25;renderMemberQuotas();
    check(getComputedStyle(quota().querySelector('.quota-value')).stroke==='rgba(30, 154, 98, 0.8)','浅色主题正常额度没有使用主题绿色');
    check(getComputedStyle(quota().querySelector('.quota-track')).stroke==='rgba(28, 27, 24, 0.18)','浅色主题底圈没有适配深色轮廓');
    delete document.documentElement.dataset.theme;
    quotaRows[0].available=false;renderMemberQuotas();check(quota().classList.contains('quota-warning'),'账户不可用时缺少警告');delete quotaRows[0].available;
    quotaRows[0].windows[0].resets_at=Date.now()/1000-1;renderMemberQuotas();check(quota().classList.contains('quota-unknown')&&quota().title==='额度未更新','过期额度伪装成新数据');
    check(getComputedStyle(quota().querySelector('.quota-value')).visibility==='hidden','额度未知时仍画出剩余比例');
    quotaFailed=true;renderMemberQuotas();check(quota().classList.contains('quota-warning')&&quota().title==='额度未更新','查询失败没有以简短提示呈现');
    check(quota().classList.contains('quota-unknown'),'查询失败仍显示旧比例');
    quotaFailed=false;quotaRows=[];renderMemberQuotas();
    check(!quota().hidden&&quota().classList.contains('quota-unknown')&&quota().title==='额度未更新','未取得数据时圆环消失或编造了比例');
    quotaRows=[{member:'gpt',billing:'subscription',updated:Date.now()/1000,note:'全部详情只放统计里',main:'p',windows:[{bucket:'p',used_percent:23.45}]}];renderMemberQuotas();
    check(quota().title==='剩 77%','无重置时间时剩余百分比没有四舍五入取整');
    check(Math.abs(Number(quota().querySelector('.quota-value').style.strokeDashoffset)-23.45)<0.000001,'短提示取整不应降低圆环比例精度');
    quotaRows[0].failed=true;renderMemberQuotas();check(quota().classList.contains('quota-unknown')&&quota().classList.contains('quota-warning')&&quota().title==='额度未更新','单成员查询失败仍显示旧比例');
    quotaFailed=false;S.members[0].api=true;quotaRows=[{member:'gpt',billing:'api',updated:Date.now()/1000,note:'示例余额',balance:{currency:'CNY',total:'12.30'}}];renderMemberQuotas();
    check(quota().classList.contains('quota-api')&&!quota().querySelector('.quota-ring'),'API 成员仍然显示百分比圆环');
    check(quota().querySelector('.quota-balance')?.checkVisibility()&&quota().textContent==='¥12.30','API 余额没有独立直接显示');
    check(quota().title.includes('¥12.30'),'悬停余额丢失');
    S.members[0].api=false;S.members[0].by_key=true;renderMemberQuotas();
    check(quota().classList.contains('quota-api')&&quota().textContent==='¥12.30','自定义密钥成员没有显示余额');
    quotaRows[0].balance={currency:'USD',total:'0.12'};renderMemberQuotas();
    check(quota().textContent==='$0.12','美元余额符号或金额不正确');
    quotaRows[0].failed=true;renderMemberQuotas();
    check(quota().classList.contains('quota-warning')&&quota().querySelector('.quota-balance').textContent==='余额更新失败','API 查询失败被掩盖');
    S.members[0].by_key=false;quotaRows[0].billing='subscription';quotaRows[0].failed=false;delete quotaRows[0].balance;quotaRows[0].windows=[{used_percent:0}];renderMemberQuotas();
    check(!quota().classList.contains('quota-api')&&quota().querySelector('.quota-value').style.strokeDashoffset==='0','从 API 切回订阅没有显示完整圆环');
    quotaRows[0].windows[0].used_percent=100;renderMemberQuotas();
    check(quota().querySelector('.quota-value').style.strokeDashoffset==='100'&&quota().classList.contains('quota-warning'),'耗尽的额度仍显示有剩余');

    S.progress={members:[{member:'gpt',label:'GPT',busy:false},{member:'claude',label:'Claude',busy:false}],executions:[]};ProgressUI.setState(S);await frame();
    check($('progressCounts').hidden&&$('progressTodayBox').hidden&&$('progressMembers').textContent==='','工作结束后还显示空进度');
    check($('noteInput').checkVisibility()&&$('noteInput').value.includes('不能改掉'),'工作结束后记事本丢失');
    pinned('工作结束时');
    const failed={...run,id:'failed',ended:Date.now()/1000,status:'失败',task_status:'已停止',metadata:{error:'示例服务断开 <连接>'}};
    S.progress.executions=[failed];ProgressUI.setState(S);await frame();
    const failure=document.querySelector('.progress-failure');
    check(failure.checkVisibility()&&failure.textContent.includes('<连接>')&&!failure.querySelector('连接'),'失败原因被折叠或被执行为 HTML');
    check(document.querySelector('[data-resume="failed"]').checkVisibility(),'失败恢复入口被藏掉');
    check(!$('progressWaitBox').hidden,'失败没有留在待处理区');
    check(!$('progressDetails').open&&$('progressDetails').hidden,'失败不该强行展开全部历史或留下空任务入口');
    ProgressUI.reset();check(document.querySelector('.progress-failure')?.textContent.includes('<连接>'),'重读聊天清掉了失败提示');
    check(failures.length===0,'有脚本异常：'+failures.join(';'));
    return {ok:true,checks};
  } catch(e) {return {ok:false,checks,error:e.stack};}
})().then(result=>realFetch('/result',{method:'POST',body:JSON.stringify(result)}));
</script>'''

if __name__ == '__main__':
    unittest.main()
