"""Top-bar, add, context menu and reader checks with real UI code and synthetic service responses."""
import functools
import http.server
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import wave

from memorynet import web_files, web_plugins
from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS

SOURCE = Path(__file__).resolve().parents[1] / 'memorynet/webui'


def _wav():
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(8000)
        out.writeframes(b'\0\0' * 4000)  # half a second of silence
    return stream.getvalue()


WAV = _wav()


def prepare(root):
    for name in ('style.css', 'files.js', 'i18n.js', 'progress.js', 'brands.js', 'voice.js', 'notepad.js'):
        shutil.copyfile(SOURCE / name, root / name)
    shutil.copytree(SOURCE / 'file-icons', root / 'file-icons')
    (root / 'vendor').mkdir()
    shutil.copyfile(SOURCE / 'vendor/office-preview.js', root / 'vendor/office-preview.js')
    app, marker, _ = (SOURCE / 'app.js').read_text(encoding='utf-8').rpartition('(async function start() {')
    if not marker:
        raise AssertionError('Window startup marker changed')
    (root / 'app.js').write_text(app, encoding='utf-8')
    page = (SOURCE / 'index.html').read_text(encoding='utf-8')
    page = re.sub(r'<script src="[a-z0-9]+\.js"></script>\s*', '', page)
    scripts = ''.join(f'<script src="{n}.js"></script>' for n in ('i18n', 'progress', 'files', 'brands', 'app', 'voice'))
    page = page.replace('</body>', scripts + CHECK + '<script src="notepad.js"></script></body>')
    (root / 'index.html').write_text(page, encoding='utf-8')


class WindowActionsTests(unittest.TestCase):
    def test_window_actions_and_drafts_at_three_viewport_widths(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行界面操作检查')
        with tempfile.TemporaryDirectory(prefix='leswi-window-actions-') as folder:
            root = Path(folder)
            prepare(root)
            finished, results, asked = threading.Event(), [], []

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_GET(self):
                    asked.append(self.path)
                    if self.path.startswith('/api/file/11/0?'):
                        code, data, kind, headers = web_files.audio_range(
                            WAV, 'audio/wav', {}, self.headers.get('Range', ''))
                        self.send_response(code)
                        self.send_header('Content-Type', kind)
                        self.send_header('Content-Length', str(len(data)))
                        for key, value in headers.items():
                            self.send_header(key, value)
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    if self.path.startswith('/api/file/11/20?'):  # a delivered WAV, sent with the real file headers
                        self.send_response(200)
                        self.send_header('Content-Type', 'audio/wav')
                        self.send_header('Content-Length', str(len(WAV)))
                        self.send_header('Content-Security-Policy', "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:")
                        self.send_header('X-Content-Type-Options', 'nosniff')
                        self.end_headers()
                        self.wfile.write(WAV)
                        return
                    super().do_GET()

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
            host = f'http://127.0.0.1:{server.server_port}'

            class Proxy(http.server.BaseHTTPRequestHandler):  # the panel proxy the web page preview goes through
                def log_message(self, *_):
                    pass

                def do_GET(self):
                    body = web_plugins._sandbox_page(host).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/html; charset=utf-8')
                    self.send_header('Content-Security-Policy', web_plugins.SANDBOX_CSP)
                    self.end_headers()
                    self.wfile.write(body)

            proxy = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
            threading.Thread(target=proxy.serve_forever, daemon=True).start()
            try:
                # The Windows review runner already confines this loopback-only fixture.
                review_flags = ['--no-sandbox'] if os.environ.get('LESWI_REVIEW_TESTS') == '1' else []
                for width in (1280, 800, 640):
                    with self.subTest(width=width), (root / f'edge-{width}.log').open('wb') as log:
                        finished.clear()
                        process = subprocess.Popen([edge, *HEADLESS, *review_flags, '--no-first-run', '--disable-extensions',
                            '--disable-background-networking', '--autoplay-policy=no-user-gesture-required',
                            '--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream',
                            f'--window-size={width},960',
                            '--user-data-dir=' + str(root / f'profile-{width}'),
                            f'{host}/?t=fake-window-token-7f3a&proxy={proxy.server_port}'], stdout=log, stderr=log)
                        try:
                            self.assertTrue(finished.wait(45), '界面操作检查未回传结果')
                            self.assertTrue(results[-1].get('ok'), results[-1])
                            self.assertGreaterEqual(results[-1]['checks'], 50)
                            self.assertNotIn('/leak-probe', asked, '网页预览跳到外部网址时请求发了出去')
                            print('WINDOW_ACTIONS_OK:', width, results[-1]['checks'], 'browser assertions')
                        finally:
                            if os.name == 'nt':
                                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            else:
                                process.terminate()
                            process.wait(timeout=15)
            finally:
                proxy.shutdown()
                proxy.server_close()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


CHECK = r'''<script>
const realFetch = window.fetch.bind(window), requests = [];
let failDraft = false, failFile = false, cancelSave = false, holdFile = null, holdDraft = null;
const galleryItems = [], historyMembers = [];
let fakeDev = false, holdMembers = null, holdMessages = null, holdState = null;
// what the server would list: a member with only private drafts counts in developer mode alone
const listedMembers = () => fakeDev ? [...historyMembers, {id:'deepseek', label:'DeepSeek'}] : historyMembers.slice();
const listedMessages = () => [{id:12,member:null,text:'重新读取到的消息'}, ...(fakeDev ? [{id:13,member:'deepseek',text:'私下草稿内容'}] : [])];
const fakeToken = new URLSearchParams(location.search).get('t');
let pageProbe = null;
addEventListener('message', e => { if (e.data?.probe) pageProbe = e.data.probe; });
const sourceText = '# 阅读标题\n\n这是正常排版的中文正文。\n\n- 第一项\n- 第二项\n\n<script>window.executed = true</' + 'script>\n\n```js\nconst value = "原始代码";\n```';
const png = Uint8Array.from(atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZnwAAAABJRU5ErkJggg=='), c=>c.charCodeAt(0));
const attachment = (name, index, preview) => ({name,index,preview,original:11,size:1200,url:`/api/file/11/${index}?space=demo`});
const mainFile = attachment('主栏原话.txt', 4, 'text');
const leakProbe = location.origin + '/leak-probe';
const laneFiles = [attachment('幻灯片.pptx',5,'office'), attachment('表格.xlsx',6,'office'), attachment('网页.html',7,'html'), attachment('跳走.html',12,'html'),
  attachment('报告.pdf',8,'pdf'), attachment('代码.py',9,'text')];
const fresh = () => ({space: {id:'demo', name:'界面操作示例'}, spaces:[{id:'demo',name:'界面操作示例'}],
  members:[],avatar_members:[],modes:[{id:'auto',label:'自动',hint:''}],mode:'auto',joint_members:[],
  life:false,lanes:['资料'],projects:[{id:'p',name:'示例项目',folder:'C:/example'}],project:'C:/example',
  power_on:false,progress:{},seq:0,dev:fakeDev,history_members:listedMembers()});
window.fetch = async (url, options = {}) => {
  const request = new URL(url, location.href), path = request.pathname;
  if (path === '/api/upload') {
    requests.push({path, upload:options.body});
    return Response.json({id:43,name:request.searchParams.get('name'),kind:'png',size:options.body.size});
  }
  const body = options.body ? JSON.parse(options.body) : {};
  requests.push({path,body});
  let result = {};
  if (path === '/api/do/draft') {
    if (holdDraft) await holdDraft;
    if (failDraft) return new Response(JSON.stringify({error:'示例草稿失败'}),{status:500});
    result = {text:body.text || '',seq:body.seq || 0};
  }
  if (path === '/api/state') {
    const state = fresh(), gate = holdState;
    holdState = null;
    if (gate) await gate;
    result = state;
  }
  if (path === '/api/messages') {  // read when asked; a held answer comes back later as it was then
    const q = request.searchParams.get('q'), items = listedMessages().filter(m => !q || m.text.includes(q)), gate = holdMessages;
    holdMessages = null;
    if (gate) await gate;
    result = items;
  }
  if (path === '/api/files') {
    const list = [{id:11,created:'2026-11-27',lane:'资料',files:laneFiles}];
    if (!request.searchParams.get('lane')) list.push({id:10,created:'2026-11-26',lane:'',files:[mainFile]});
    result = {items:list,before:null};
  }
  if (path === '/api/notices') result = [];
  if (path === '/api/history-members') {
    const listed = listedMembers(), gate = holdMembers;
    holdMembers = null;
    if (gate) await gate;
    result = listed;
  }
  if (path === '/api/do/gallery') result = {items:galleryItems,usage:0,cap:100};
  if (path === '/api/do/notepad') result = {rev:1,notes:[]};
  if (path === '/api/do/voice_config') result = {sensevoice:true,max_seconds:30,max_bytes:6*1024*1024};
  if (path === '/api/do/voice_begin') result = {id:'test-recording'};
  if (path === '/api/do/voice_status') result = {state:'done'};
  if (path === '/api/do/chat_import_status') result = {imports:[{id:3,title:'样本聊天',state:'saved',done:0,total:0}]};
  if (path === '/api/do/chat_import_profile' || path === '/api/do/chat_import_profile_edit') {
    result = {title:'样本档案',revision:4,traits:[],trait_conflicts:[],entries:body.delete ? [] :
      [{id:'interaction',label:'互动方式',status:'有依据',samples:3,span:[],evidence:[],value:'先听对方说完'}]};
  }
  if (path === '/api/yard/automation') result = {paused:false};
  if (path === '/api/yard/pause') result = {paused:true};
  if (path === '/api/yard/resume') result = {paused:false};
  if (path === '/api/do/save_file') result = {ok:!cancelSave};
  if (path === '/api/do/preview_sandbox') result = {origin:'http://127.0.0.1:' + new URLSearchParams(location.search).get('proxy')};
  if (path.startsWith('/api/file/')) {
    if (holdFile) await holdFile;
    if (path.endsWith('/2')) return new Response(JSON.stringify({kind:'docx',blocks:[['h1','Word 大标题'],['table',[['表格内容']]]]}));
    if (path.endsWith('/5')) return new Response(JSON.stringify({kind:'pptx',slides:[['首页'],['第二页内容']]}));
    if (path.endsWith('/6')) return new Response(JSON.stringify({kind:'xlsx',sheets:[{name:'订单',rows:[['1',['金额','42']]]}, {name:'库存',rows:[['2',['现货']]]}]}));
    if (path.endsWith('/7')) return new Response('<h1>网页标题</h1><meta http-equiv="refresh" content="0;url=/api/state">'
      + '<img src="/api/secret" onerror="parent.executed=true"><a href="/api/state">内链</a><script>parent.executed=true</' + 'script>'
      + '<svg viewBox="0 0 10 10" width="40" height="40"><circle id="dot" cx="5" cy="5" r="3"/><use xlink:href="#dot"/></svg>'
      // The page reports what it can see (forwarded by the proxy), then navigates itself to an outside address that
      // must never be asked for. Edge may refuse that before the page unloads, so it then leaves for about:blank.
      + '<script>onload=()=>requestAnimationFrame(()=>{let up="blocked";try{up=top.location.href}catch(e){}'
      + 'const page=document.documentElement.outerHTML;parent.postMessage({probe:{seen:[document.baseURI,location.href,document.referrer,up,page].join(" "),'
      + 'svg:document.querySelector("circle").getBoundingClientRect().width,csp:document.head.firstElementChild.content,'
      + 'clean:!page.includes("/a"+"pi/")&&!page.includes("refr"+"esh")}},"*");setTimeout(()=>location.href=' + JSON.stringify(leakProbe) + ',100);setTimeout(()=>location.href="about:blank",300)})</' + 'script>');
    // This one leaves while it is still loading: its first load already belongs to where it went.
    if (path.endsWith('/12')) return new Response('<script>location.href="about:blank"</' + 'script><p>'
      + '尚未加载完的正文</p>');
    if (path.endsWith('/8')) return new Response(png, {headers:{'Content-Type':'image/png','X-Leswi-PDF-Pages':'2'}});
    if (path.endsWith('/9')) return new Response('def start():\n    return 8');
    if (path.endsWith('/4')) return new Response('纯文本原话');
    return new Response(sourceText, {status:failFile?500:200});
  }
  return new Response(JSON.stringify(result));
};
const frame = () => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
const wait = async fn => { for(let i=0;i<200;i++){if(fn()) return;await new Promise(r=>setTimeout(r,10));} throw new Error('等待界面超时'); };
window.windowActionsCheck = async () => {
  let checks = 0;
  const check = (ok,why) => {checks++;if(!ok) throw new Error(why);};
  const fileActionsSince = start => requests.slice(start).filter(({path}) =>
    /^\/api\/do\/(copy_file|save_file|open_file|show_file|open_link)$/.test(path));
  I18N.set('zh'); applyTheme('light'); S=fresh(); wire(); await showSpace(S);
  laneSpace=S.space.id; draftSpace=S.space.id; draftLane='资料'; lane='资料';
  await loadHomePause(); await frame();
  const tabs = document.querySelector('.workspace-tabs');
  check([...tabs.children].map(el=>el.id).join(',')==='workTab,lifeTab'
    && $('newSpace').closest('.brand') && $('newSpace').getBoundingClientRect().bottom<=tabs.getBoundingClientRect().top,
    '新建加号没有移到工作和聊天上方');
  $('newSpace').click();
  check($('newSpaceMenu').open && $('newSpaceMenu').querySelectorAll('[data-new-space]').length===2,'加号没有保留两个新建入口');
  $('newSpace').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  check(!$('newSpaceMenu').open && document.activeElement===$('newSpace'),'退出新建菜单后没有恢复焦点');
  check(!$('moreBtn') && !$('moreMenu'), '顶栏还留着更多菜单');
  for(const id of ['historyBtn','rollback','homePause','stopAll']) {
    const b=$(id),r=b.getBoundingClientRect(),p=$('topbar').getBoundingClientRect();
    check(b.parentElement.classList.contains('top-right') && b.checkVisibility(), id+': 功能没有直接显示');
    check(r.left>=p.left && r.right<=p.right+1 && r.bottom<=p.bottom+1, id+': 按钮被挤出顶栏');
  }
  check($('statsBtn').closest('.side-foot') && $('statsBtn').checkVisibility(), '统计入口没有保留在左下空间列表');
  const statsRect=$('statsBtn').getBoundingClientRect(), sideRect=$('sidebar').getBoundingClientRect();
  check(statsRect.left>=sideRect.left && statsRect.right<=sideRect.right+1 && statsRect.bottom<=sideRect.bottom+1, '统计按钮被挤出左栏');
  await flipHomePause();
  check($('homePause').classList.contains('paused') && $('homePause').parentElement.classList.contains('top-right'), '暂停后按钮位置改变');
  await flipHomePause();
  check(!$('homePause').classList.contains('paused') && $('homePause').textContent==='暂停家里接力', '恢复接力失效');
  check($('attach').title==='添加' && $('attach').getAttribute('aria-label')==='添加', '加号提示不正确');
  check($('attach').querySelector('path').getAttribute('d')==='M12 5v14M5 12h14', '不是加号图形');
  let picked = 0; $('fileInput').click=()=>picked++; $('attach').click();
  check(picked===1, '加号未保留原来的文件选择入口');
  const sendRect=$('send').getBoundingClientRect(),composer=$('composer').getBoundingClientRect();
  check(sendRect.right<=composer.right && sendRect.left>=composer.left, '发送按钮被挤出输入框');
  const context = (target,x=innerWidth-2,y=innerHeight-2) => {
    const e=new MouseEvent('contextmenu',{bubbles:true,cancelable:true,clientX:x,clientY:y});
    target.dispatchEvent(e); check(e.defaultPrevented,'浏览器默认右键菜单未拦截'); return $('contextMenu');
  };
  $('input').value='还没有发出去的中文\n第二行'; editDraft();
  check($('input').spellcheck===false, '聊天输入框仍启用浏览器校对');
  const composingEnter = new KeyboardEvent('keydown',{key:'Enter',isComposing:true,bubbles:true,cancelable:true});
  $('input').dispatchEvent(composingEnter);
  check(!composingEnter.defaultPrevented && !requests.some(q=>q.path==='/api/do/send'), '中文组词时回车被拦截或误发送');
  let menu=context($('input'));
  check([...menu.querySelectorAll('button')].map(b=>b.textContent).join('|')==='粘贴|刷新当前界面|全选', '空选区的输入框右键缺少粘贴');
  let r=menu.getBoundingClientRect();
  check(r.right<=innerWidth && r.bottom<=innerHeight && r.left>=0 && r.top>=0, '边缘右键菜单超出窗口');
  menu.querySelector('[data-select]').click();
  check($('input').selectionStart===0 && $('input').selectionEnd===$('input').value.length, '输入框全选无效');
  $('noteInput').value='记事本里没提交的内容'; menu=context($('noteInput'));menu.querySelector('[data-select]').click();
  check($('noteInput').selectionEnd===$('noteInput').value.length,'记事本全选无效');
  $('thread').innerHTML='<p>选中正文，而不是整个软件</p>';menu=context($('thread').firstChild);menu.querySelector('[data-select]').click();
  check(getSelection().toString()==='选中正文，而不是整个软件','正文全选范围不对');
  let clipboardText = '', clipboardImage = null;
  Object.defineProperty(navigator,'clipboard',{value:{
    writeText: async text => { clipboardText = text; },
    write: async ([item]) => { clipboardImage = await item.getType('image/png'); },
    readText: async () => clipboardText,
    read: async () => clipboardImage ? [new ClipboardItem({'image/png':clipboardImage})]
      : [new ClipboardItem({'text/plain':new Blob([clipboardText],{type:'text/plain'})})],
  }});
  menu=context($('thread').firstChild);
  check(!menu.querySelector('[data-paste]'),'聊天正文不应显示粘贴');
  await menu.querySelector('[data-copy-text]').onclick();
  check(clipboardText==='选中正文，而不是整个软件','没有复制选中的正文');
  $('input').focus(); $('input').setSelectionRange(0,3);
  menu=context($('input')); await menu.querySelector('[data-copy-text]').onclick();
  check(clipboardText==='还没有','没有复制输入框里选中的文字');
  clipboardText='替换'; menu=context($('input')); await menu.querySelector('[data-paste]').onclick();
  check($('input').value==='替换发出去的中文\n第二行','粘贴文字没有替换输入框的选区');
  $('noteInput').setSelectionRange(0,$('noteInput').value.length);
  menu=context($('noteInput')); await menu.querySelector('[data-paste]').onclick();
  check($('noteInput').value==='替换','记事本右键粘贴文字失败');
  const pics=document.createElement('div'); pics.className='pics';
  const image=document.createElement('img'); pics.append(image); $('thread').append(pics);
  image.src=URL.createObjectURL(new Blob([png],{type:'image/png'})); await image.decode();
  menu=context(image); await menu.querySelector('[data-copy-image]').onclick();
  check(clipboardImage?.type==='image/png' && clipboardImage.size>0,'图片没有按 PNG 复制');
  menu=context($('input')); await menu.querySelector('[data-paste]').onclick();
  await wait(()=>pending.some(file=>file.id===43));
  check(requests.find(entry=>entry.path==='/api/upload')?.upload.type==='image/png'
    && pending.some(file=>file.name==='粘贴的图片1.png'),'右键粘贴图片没有加到待发附件');
  const firstPreview = $('chips').querySelector('.attachment-preview');
  check(firstPreview?.matches('button') && !firstPreview.closest('.att').querySelector('.nm, .sz'),
    '待发图片缺少缩略图按钮，或仍显示文件名和大小');
  const inputBeforePreview = $('input').value;
  addAttachment({id:44,name:'第二张截图.png',kind:'png',size:png.length,preview:image.src}, S.space.id);
  $('chips').querySelector('.attachment-preview').click();
  check(!$('viewer').hidden && $('viewerImg').src===pending.find(file=>file.id===43).preview
    && $('viewer').querySelector('[data-v="count"]').textContent==='1 / 2','待发图片没有打开为同组大图');
  $('viewer').querySelector('[data-v="next"]').click();
  check($('viewerImg').alt==='第二张截图.png','待发大图没有切到下一张');
  $('viewer').querySelector('[data-v="in"]').click();
  check($('viewerImg').classList.contains('zoomed'),'待发大图不能放大');
  window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',cancelable:true}));
  check($('viewer').hidden && $('input').value===inputBeforePreview && pending.some(file=>file.id===44),
    '关闭预览后草稿或附件丢了');
  $('chips').querySelectorAll('.attachment-preview')[1].nextElementSibling.click();
  check(!pending.some(file=>file.id===44) && pending.some(file=>file.id===43),'待发图片的移除按钮影响了别的附件');
  menu=context($('noteInput')); await menu.querySelector('[data-paste]').onclick();
  await wait(()=>$('notePending').querySelector('img'));
  check($('notePending').querySelector('img').src.startsWith('data:image/png'),'右键粘贴没有加入记事本截图');
  $('notePending').querySelector('button').click(); URL.revokeObjectURL(image.src);
  $('input').setSelectionRange(0,0);
  menu=context($('input')); menu.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true,cancelable:true}));
  check(document.activeElement===menu.querySelector('[data-refresh]'),'方向键未移动右键菜单焦点');
  menu.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));
  check(menu.hidden && document.activeElement===$('input'),'Esc 未关闭右键菜单并恢复焦点');
  pending=[{id:42,name:'待发附件.txt',kind:'file',chars:10}]; renderChips();
  const draft=$('input').value, note=$('noteInput').value, url=location.href;
  const draftRequests=()=>requests.filter(q=>q.path==='/api/do/draft');
  await refreshCurrentView();
  check(location.href===url && $('input').value===draft,'刷新丢失未发送文字或发生页面导航');
  check(pending.length===1 && pending[0].id===42 && $('chips').textContent.includes('待发附件.txt'),'刷新丢失待发附件');
  check($('noteInput').value===note,'刷新丢失记事本未提交内容');
  check(draftRequests().at(-1).body.space==='demo' && draftRequests().at(-1).body.lane==='资料' && draftRequests().at(-1).body.text===draft,'刷新前没有按原附栏保存草稿');
  check($('thread').textContent.includes('重新读取到的消息'),'刷新没有重新读取聊天');
  check(!requests.some(q=>q.path==='/api/do/send'),'刷新擅自发送消息');
  failDraft=true;const before=requests.filter(q=>q.path==='/api/state').length;
  await refreshCurrentView();failDraft=false;
  check(requests.filter(q=>q.path==='/api/state').length===before && $('input').value===draft,'草稿保存失败后仍刷新或丢字');
  check($('toast').textContent.includes('未发送的内容仍保留'),'刷新失败没有解释');
  let releaseDraft; holdDraft=new Promise(r=>releaseDraft=r);
  const inRefresh=refreshCurrentView(); await frame(); $('input').value+='\n保存期间又打的字'; editDraft();
  releaseDraft();holdDraft=null;await inRefresh;
  check($('input').value.endsWith('保存期间又打的字') && draftDirty,'刷新覆盖了保存期间新打的字');
  clearTimeout(draftTimer);
  const files=[attachment('阅读文档.md',1,'text'), attachment('报告.docx',2,'office'),
    {...attachment('程序.exe',3,''),system_open:false}, attachment('回复.wav',20,'audio')];
  const host=document.createElement('div');$('thread').append(host);FileCards.mount(host,files);
  const cards=host.querySelectorAll('.file-card');
  const loaded = audio => new Promise(done => { audio.onloadedmetadata = () => done(audio.duration); audio.onerror = () => done(-1); audio.load(); });
  const cardAudio=cards[3].querySelector('audio.file-card-audio');
  check(cardAudio && !cards[0].querySelector('audio'),'音频卡上没有播放条，或别的文件也出了播放条');
  check(Math.abs(await loaded(cardAudio)-0.5)<0.05,'文件卡上的播放条读不出 WAV');
  const bar=cardAudio.getBoundingClientRect(), box=cards[3].getBoundingClientRect();
  check(bar.width>0 && bar.left>=box.left && bar.right<=box.right,'播放条超出文件卡');
  await cards[3].querySelector('.file-card-open').onclick();
  const readerAudio=$('filePreview').querySelector('audio.file-preview-audio');
  check(readerAudio && Math.abs(await loaded(readerAudio)-0.5)<0.05 && !$('filePreview').textContent.includes('暂不支持'),'打开音频没有出播放器');
  const tab = (el, shiftKey=false) => { el.focus(); const e=new KeyboardEvent('keydown',{key:'Tab',shiftKey,bubbles:true,cancelable:true}); el.dispatchEvent(e); return e.defaultPrevented; };
  const readerSave=$('filePreview').querySelector('[data-save]');
  check(!tab($('filePreview').querySelector('.file-preview-content')),'预览内容后按 Tab 跳过了播放器');
  check(tab(readerAudio) && document.activeElement===readerSave,'播放器上按 Tab 没回到另存为');
  check(tab(readerSave,true) && document.activeElement===readerAudio,'另存为上按 Shift+Tab 没回到播放器');
  $('filePreview').querySelector('[data-close]').click();
  const voice = document.createElement('div'); $('thread').append(voice);
  FileCards.mount(voice,[{...attachment('语音',0,'voice'),caption:'语音转写'}]);
  const voicePlayer = voice.querySelector('.voice-player'), play = voicePlayer.querySelector('.voice-play'),
    seek = voicePlayer.querySelector('input'), audio = voicePlayer.querySelector('audio'),
    options = voicePlayer.querySelector('.voice-options');
  check(play.checkVisibility() && audio.hidden && seek.disabled && voice.textContent.includes('语音转写'),'语音条初始状态不正确');
  play.click();
  await wait(()=>!seek.disabled && audio.seekable.length && play.getAttribute('aria-label')==='暂停语音');
  play.click();
  await wait(()=>play.getAttribute('aria-label')==='播放语音');
  seek.value='0.2'; seek.dispatchEvent(new Event('input'));
  await wait(()=>!audio.seeking);
  check(Math.abs(audio.currentTime-0.2)<0.05 && voicePlayer.querySelector('.voice-time').textContent==='0:01'
    && seek.style.getPropertyValue('--played')!=='0%',
    '语音条没有更新时长和快进位置：'+[audio.currentTime,seek.value,voicePlayer.querySelector('.voice-time').textContent]);
  play.click(); await wait(()=>audio.ended && !voicePlayer.classList.contains('is-playing'));
  check(play.getAttribute('aria-label')==='播放语音','播放完没有恢复播放按钮');
  options.click();
  check(audio.checkVisibility() && audio.controls && options.getAttribute('aria-expanded')==='true','展开播放选项没有显示完整控件');
  options.click();

  const record = $('voiceRecord'), status = $('voiceStatus');
  check($('voiceBar').hidden && !$('voiceChoose') && !$('voiceFile'),'工作区出现录音入口，或仍有提交 WAV 按钮');
  VoiceUI.show({id:'demo',life:'single'});
  await wait(()=>record.checkVisibility());
  check(record.closest('.composer-bar')===$('send').closest('.composer-bar')
    && record.getBoundingClientRect().right<=$('send').getBoundingClientRect().left,'麦克风没有放到发送按钮旁');
  const draftBeforeVoice = $('input').value;
  const recorderStart = record.onclick();
  check(status.textContent==='正在打开麦克风…' && $('send').inert,'打开麦克风时没有切换输入区');
  await recorderStart;
  check(status.textContent==='正在录音…' && !$('input').checkVisibility({visibilityProperty:true})
    && record.getAttribute('aria-label')==='停止并发送','录音时输入区或停止按钮状态不正确：'+status.textContent);
  $('voiceCancel').focus(); $('voiceCancel').click();
  check($('input').value===draftBeforeVoice && $('input').checkVisibility({visibilityProperty:true})
    && !$('send').inert && document.activeElement===record,'取消录音后未恢复草稿、发送按钮或焦点');
  await record.onclick();
  await new Promise(resolve=>setTimeout(resolve,350));
  await record.onclick();
  const submittedVoice = requests.find(({path})=>path==='/api/do/voice_submit');
  check(submittedVoice?.body.audio.startsWith('UklGR') && $('input').value===draftBeforeVoice && !status.textContent,
    '停止录音没有提交 WAV 或未恢复输入区：'+status.textContent);
  VoiceUI.show(undefined);
  check($('voiceBar').hidden,'切换离开陪伴区后没有隐藏录音按钮');
  menu=context(cards[1].querySelector('.file-card-name'));
  const copyAction=menu.querySelector('[data-copy-file]');
  check(copyAction?.textContent==='复制文件' && document.activeElement===copyAction,'文件卡右键未显示复制文件');
  menu.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowUp',bubbles:true,cancelable:true}));
  check(document.activeElement===menu.querySelector('[data-select]'),'文件卡右键菜单无法向上选取');
  let actionStart = requests.length;
  copyAction.click();
  check(menu.hidden && document.activeElement===cards[1].querySelector('.file-card-open'),'右键复制未关闭菜单或恢复焦点');
  let actions = fileActionsSince(actionStart);
  check(actions.length===1 && actions[0].path==='/api/do/copy_file' && actions[0].body.index===2
    && actions[0].body.space==='demo','文件卡右键没有复制所选原件的副本');
  menu=context($('input'));
  check(!menu.querySelector('[data-copy-file]'),'输入框右键误显示复制文件');
  menu.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));
  await cards[0].querySelector('.file-card-open').onclick();await frame();
  let reader=$('filePreview');
  check(reader && reader.querySelector('h1').textContent==='阅读标题','Markdown 没有正常阅读排版');
  check(reader.querySelectorAll('li').length===2 && reader.querySelector('pre code').textContent.includes('原始代码'),'列表或代码没有排版');
  check(!reader.querySelector('script') && !window.executed,'文档中的脚本被执行');
  check(reader.querySelector('article').dataset.i18nSkip!==undefined,'预览正文会被界面翻译');
  const shell=reader.querySelector('.file-preview-shell').getBoundingClientRect();
  check(shell.left>=0 && shell.right<=innerWidth && shell.top>=0 && shell.bottom<=innerHeight,'窄窗口预览超出屏幕');
  check(reader.querySelector('article').scrollWidth<=reader.querySelector('article').clientWidth+1,'文档正文横向溢出');
  actionStart = requests.length;
  await reader.querySelector('[data-save]').onclick();
  actions = fileActionsSince(actionStart);
  check(actions.length===1 && actions[0].path==='/api/do/save_file' && actions[0].body.space==='demo'
    && !actions[0].body.open_after,'预览里的保存串空间或擅自外部打开');
  cancelSave=true;await reader.querySelector('[data-save]').onclick();cancelSave=false;
  check(!reader.querySelector('.file-preview-error').textContent && !reader.querySelector('[data-save]').disabled,'取消保存被当作失败或锁死按钮');
  I18N.set('en');await frame();
  check(reader.querySelector('h1').textContent==='阅读标题' && reader.querySelector('[data-save]').textContent==='Save as','切语言翻译了正文或没翻译按钮');
  I18N.set('zh');reader.querySelector('[data-close]').click();
  failFile=true;await cards[0].querySelector('.file-card-open').onclick();failFile=false;
  check($('filePreview').querySelector('.file-preview-error').textContent.includes('预览失败'),'读取失败没有解释');
  await cards[1].querySelector('.file-card-open').onclick();reader=$('filePreview');
  check(document.querySelectorAll('#filePreview').length===1 && reader.querySelector('h1')?.textContent==='Word 大标题'
    && reader.querySelector('td')?.textContent==='表格内容','重复预览没有替换或 Word 未显示标题和表格');
  reader.querySelector('[data-close]').click();
  cards[1].querySelector('[aria-expanded]').click();
  actionStart = requests.length;
  await cards[1].querySelector('.file-card-menu button').onclick();
  actions = fileActionsSince(actionStart);
  check(actions.length===1 && actions[0].path==='/api/do/open_file' && actions[0].body.index===2,'系统打开入口参数错误');
  cards[1].querySelector('[aria-expanded]').click();
  actionStart = requests.length;
  await cards[1].querySelectorAll('.file-card-menu button')[1].onclick();
  actions = fileActionsSince(actionStart);
  check(actions.length===1 && actions[0].path==='/api/do/show_file' && actions[0].body.space==='demo','文件夹操作串空间');
  await cards[2].querySelector('.file-card-open').onclick();reader=$('filePreview');
  check(reader.textContent.includes('暂不支持') && cards[2].querySelector('.file-card-menu button').disabled,'可执行文件可以直接运行');
  reader.querySelector('[data-close]').click();
  let releaseFile;holdFile=new Promise(r=>releaseFile=r);
  const waiting=cards[0].querySelector('.file-card-open').onclick();
  $('filePreview').querySelector('[data-close]').click();releaseFile();holdFile=null;await waiting;
  check(!$('filePreview'),'关闭后的迟到请求重新打开预览');
  check(location.href===url && !host.querySelector('a[href*="/api/file/"]'),'文件入口仍暴露内部地址');
  check($('input').value.endsWith('保存期间又打的字') && $('noteInput').value===note && pending[0].id===42,'预览或保存影响了未提交内容');
  $('historyBtn').click(); $('histFiles').click();
  await wait(()=>$('histList').querySelectorAll('.file-card').length===6);
  check(!$('histList').textContent.includes('主栏原话') && $('histFiles').getAttribute('aria-pressed')==='true','附栏历史文件混入其他栏');
  await openLane(''); await wait(()=>$('histList').querySelectorAll('.file-card').length===7);
  const find = name => [...$('histList').querySelectorAll('.file-card-open')].find(button=>button.title===name);
  menu=context(find('表格.xlsx'));
  actionStart = requests.length;
  menu.querySelector('[data-copy-file]').click();
  actions = fileActionsSince(actionStart);
  check(actions.length===1 && actions[0].path==='/api/do/copy_file' && actions[0].body.index===6,
    '历史文件卡右键没有复制所选文件');
  for (const [name, format, mark] of [['主栏原话.txt','text','TXT'], ['幻灯片.pptx','slides','pptx.svg'],
    ['表格.xlsx','excel','xlsx.svg'], ['网页.html','html','html5.svg'], ['报告.pdf','pdf','PDF'], ['代码.py','python','python.svg']]) {
    const icon = find(name)?.querySelector('.file-format-icon');
    check(icon?.dataset.format===format, name+' 的历史文件图标不正确');
    if (mark.endsWith('.svg')) {
      check(icon.tagName==='IMG' && icon.getAttribute('src')==='/file-icons/'+mark, name+' 未使用本地图标');
      await icon.decode();
    } else {
      check(icon.tagName==='SPAN' && icon.textContent===mark, name+' 未显示格式缩写');
    }
  }
  for (const [name, verify] of [
    ['主栏原话.txt', panel=>panel.querySelector('pre')?.textContent==='纯文本原话'],
    ['幻灯片.pptx', panel=>panel.querySelectorAll('.file-slide').length===2 && panel.textContent.includes('第二页内容') && panel.querySelector('[data-save]')],
    ['表格.xlsx', panel=>{const sheet=panel.querySelector('select'); if(!sheet || !panel.textContent.includes('42')) return false;
      sheet.selectedIndex=1; sheet.dispatchEvent(new Event('change')); return panel.querySelector('td')?.textContent==='现货';}],
    ['网页.html', async panel=>{const frame=panel.querySelector('iframe'), viewport=frame.parentElement;
      const shell=panel.querySelector('.file-preview-shell').getBoundingClientRect();
      check(shell.width>=innerWidth-34 && frame.clientWidth>=1200 && frame.clientHeight>innerHeight*.8, '网页预览未获得桌面视口');
      if (viewport.clientWidth<1200) {
        viewport.scrollLeft=1200;
        check(viewport.scrollLeft>0 && panel.querySelector('[data-close]').checkVisibility(), '窄窗口不能横向查看网页');
      }
      check(new URL(frame.src).origin!==location.origin && !frame.src.includes(fakeToken) && !frame.srcdoc, '网页预览没有放进独立的代理页');
      check(panel.querySelector('.file-preview-risk')?.textContent.includes('可能被带走'), '网页预览没有先说明内容可能被带走');
      await wait(()=>pageProbe);
      check(!pageProbe.seen.includes(fakeToken) && pageProbe.seen.includes('网页标题'), '网页能看到主窗口的凭据：'+pageProbe.seen.slice(0,200));
      check(pageProbe.svg>0 && pageProbe.csp.includes("connect-src 'none'") && pageProbe.clean && !window.executed, '网页脚本、SVG 或过滤规则不对：'+JSON.stringify({svg:pageProbe.svg,csp:pageProbe.csp,clean:pageProbe.clean,executed:window.executed}));
      await wait(()=>!panel.querySelector('iframe'));
      return panel.textContent.includes('预览已关掉');}],
    ['跳走.html', async panel=>{await wait(()=>!panel.querySelector('iframe')); return panel.textContent.includes('预览已关掉');}],
    ['报告.pdf', async panel=>{const buttons=panel.querySelectorAll('.file-pdf-nav button');
      if (buttons.length!==2 || !buttons[0].disabled || buttons[1].disabled || !panel.querySelector('img')?.src.startsWith('blob:')) return false;
      await buttons[1].onclick(); return panel.querySelector('.file-pdf-nav span').textContent==='2 / 2' && buttons[1].disabled;}],
    ['代码.py', panel=>panel.querySelector('.code-token')?.textContent==='def' && panel.querySelector('pre').textContent==='def start():\n    return 8'],
  ]) {
    await find(name).onclick(); const panel=$('filePreview'); check(await verify(panel), name+' 未正常预览');
    panel.querySelector('[data-close]').click();
  }
  const replyGallery = (id, task, version) => ({id,task,version,full:true,subject:'测试样图',days_left:null,
    url:'/api/gallery/' + id + '?space=demo'});
  const otherDrawing = messageEl({id:800,member:'codex',text:'另一组',gallery:[replyGallery(35,81,1)]});
  const samples = [replyGallery(38,82,1), replyGallery(39,82,2)];
  const drawing = messageEl({id:801,member:'codex',text:'本组',gallery:samples});
  $('thread').append(otherDrawing,drawing);
  const drawRequest = {id:'sample-test', event_space:S.space.id, status:'choose', background:true, choose:true,
    member:'codex', label:'Codex', reply:801, results:[38,39], lane};
  onEvent('skill_update', drawRequest);
  const choices = () => [...drawing.querySelectorAll('figure > [data-draw-sample]')];
  check(choices().map(b=>b.dataset.drawSample).join() === '38,39', '选样图按钮没有贴在各自图片下');
  check(!otherDrawing.querySelector('[data-draw-sample]') && !$('thread').querySelector('[data-skill-request="sample-test"]'),
    '其他图片或末尾的独立编号卡拿到了选图动作');
  const otherRequest = {...drawRequest,id:'skip-test',reply:800,results:[35]};
  onEvent('skill_update', otherRequest);
  const skip = otherDrawing.querySelector('[data-draw-discard]');
  check(skip?.textContent === '这组不用了', '另一组没有可见的跳过动作');
  await skip.onclick();
  const cancellation = requests.findLast(r=>r.path==='/api/do/draw_sample_answer')?.body;
  check(cancellation?.id === 'skip-test' && cancellation.cancel === true && cancellation.picture === undefined,
    '跳过一组时发出了选图请求或用了另一组的编号');
  onEvent('skill_update', {...otherRequest,status:'discarded'});
  check(!otherDrawing.querySelector('[data-draw-discard], [data-draw-sample]')
    && otherDrawing.textContent.includes('已取消选图') && choices().length === 2,
    '取消后没收起本组按钮，或误取消了其他组');
  updateFigure({...samples[1],favorite:true});
  check(choices()[1]?.dataset.drawSample === '39', '更新画廊收藏后，选样图按钮丢失');
  await choices()[1].onclick();
  const sampleAnswer = requests.findLast(r=>r.path==='/api/do/draw_sample_answer')?.body;
  check(sampleAnswer?.id === 'sample-test' && sampleAnswer.picture === 39 && sampleAnswer.space === S.space.id,
    '选第 2 张没有把该组的第 2 张图交回去');
  onEvent('skill_update', {...drawRequest,status:'done'});
  check(!choices().length && !drawing.querySelector('[data-draw-discard]') && drawing.textContent.includes('已交回原任务'), '提交后按钮没有收起或状态跑到别处');
  otherDrawing.remove(); drawing.remove();
  const galleryTab = $('histView');
  galleryTab.value = 'gallery'; galleryTab.dispatchEvent(new Event('change'));
  await wait(()=>$('histList').textContent.includes('还没有画过图'));
  galleryItems.push({id:1, task:1, version:1, subject:'雨夜车厢', name:'车厢.png', url:'/api/gallery/1?space=demo'});
  const beforeGalleryEvent = requests.length;
  onEvent('gallery_ready', {event_space:'other'});
  check(requests.length===beforeGalleryEvent,'别的空间出图刷新了当前画廊');
  onEvent('gallery_ready', {event_space:'demo'});
  await wait(()=>$('histList').querySelector('figure[data-gid="1"]'));
  check($('histList').textContent.includes('雨夜车厢'),'收到图片完成信号后没有刷新画廊');
  // review 2026-12-10: a member's first reply in a new space must show up in the speaker list, open or reopened
  const speakers = () => [...$('histView').options].map(o => o.value);
  historyMembers.push({id:'claude', label:'Claude'});
  onEvent('reply', {event_space:'other', member:'claude', id:899980, text:'别处的回答。'});
  await new Promise(r => setTimeout(r, 50));
  check(!speakers().includes('claude'), '别的空间的回答改了当前空间的历史名单');
  onEvent('reply', {event_space:'demo', member:'claude', id:899981, text:'新空间的第一条回答。'});
  await wait(() => speakers().includes('claude'));
  check($('histView').value === 'gallery', '名单更新后历史视图被换掉');
  historyMembers.push({id:'gemini', label:'Gemini'});
  $('historyBtn').click(); check($('drawer').hidden, '历史没有关上');
  $('historyBtn').click();
  await wait(() => speakers().includes('gemini'));
  check(speakers().join() === 'all,claude,gemini,joint,gallery', '重开历史后名单不对：' + speakers().join());
  // review 2026-12-10: the list read on opening came back after a newer one, and took the new speaker away again
  let release; holdMembers = new Promise(r => { release = r; });
  $('historyBtn').click(); $('historyBtn').click();  // closed and opened: this read is held with the list as it was
  historyMembers.push({id:'gpt', label:'GPT'});
  onEvent('reply', {event_space:'demo', member:'gpt', id:899982, text:'第一次回答。'});
  await wait(() => speakers().includes('gpt'));
  release(); await new Promise(r => setTimeout(r, 80));
  check(speakers().includes('gpt'), '晚到的旧名单把新成员盖掉了：' + speakers().join());
  holdState = new Promise(r => { release = r; });
  const lateState = refresh();  // a whole state asked for before the next list comes back late too
  historyMembers.push({id:'codex', label:'Codex'});
  await syncHistMembers();
  release(); await lateState;
  check(speakers().includes('codex'), '晚到的整份状态把新成员盖掉了：' + speakers().join());
  // review 2026-12-10: developer mode off again, the open history kept the private drafts on show
  const view = $('histView'), shownText = () => $('histList').textContent;
  view.value = 'all'; view.dispatchEvent(new Event('change'));
  await wait(() => shownText().includes('重新读取到的消息'));
  fakeDev = true; await act('dev', {on:true}); await refresh();
  await wait(() => shownText().includes('私下草稿内容'));
  view.value = 'deepseek'; view.dispatchEvent(new Event('change'));
  holdMessages = new Promise(r => { release = r; });
  const draftPage = loadHistory(true);  // asked in developer mode, answered after it is off
  let releaseDevState;
  holdState = new Promise(r => { releaseDevState = r; });
  const lateDevState = refresh();
  fakeDev = false; await act('dev', {on:false}); await refresh();
  check(view.value === 'all' && !speakers().includes('deepseek'), '切回普通模式后筛选不对：' + view.value + ' / ' + speakers().join());
  await wait(() => shownText().includes('重新读取到的消息'));
  release(); await draftPage; await new Promise(r => setTimeout(r, 50));
  check(!shownText().includes('私下草稿内容'), '切回普通模式后打开的历史仍显示草稿');
  releaseDevState(); await lateDevState;
  check(!S.dev && !speakers().includes('deepseek'), '晚到的整页响应恢复了开发者模式或草稿成员');
  fakeDev = true; await act('dev', {on:true}); await refresh();
  searchHistory('内容');
  await wait(() => shownText().includes('私下草稿内容'));
  holdMessages = new Promise(r => { release = r; });
  const draftSearch = loadHistory(true);
  fakeDev = false; await act('dev', {on:false}); await refresh();
  await wait(() => $('histFound').textContent === '没找到');
  release(); await draftSearch; await new Promise(r => setTimeout(r, 50));
  check(!shownText().includes('私下草稿内容') && $('histFound').textContent === '没找到', '切回普通模式后搜索结果仍有草稿');
  searchHistory('');
  await openChatImport('sample', '测试成员');
  document.querySelector('[data-import-profile]').click();
  await wait(() => $('originalProfile'));
  const edits = () => requests.filter(q => q.path === '/api/do/chat_import_profile_edit');
  const nativeConfirm = window.confirm, prompts = [];
  let allowDelete = false;
  window.confirm = text => { prompts.push(text); return allowDelete; };
  try {
    const deleteEntry = () => $('originalProfile').querySelector('[data-profile-delete]').click();
    deleteEntry();
    check(prompts.length === 1 && edits().length === 0, '取消删除不应提交编辑');
    allowDelete = true;
    deleteEntry();
    await wait(() => !$('originalProfile').querySelector('[data-profile-delete]'));
    check(prompts.length === 2 && edits().length === 1 && edits()[0].body.delete === true
      && edits()[0].body.entry === 'interaction', '确认后应只删除当前互动条目');
  } finally {
    window.confirm = nativeConfirm;
  }
  return {ok:true,checks,width:innerWidth};
};
if(!new URLSearchParams(location.search).has('demo')) {
  window.windowActionsCheck().catch(e=>({ok:false,error:e.stack})).then(result=>realFetch('/result',{method:'POST',body:JSON.stringify(result)}));
}
</script>'''
