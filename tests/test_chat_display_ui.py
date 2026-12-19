"""Chat-only browser checks: production renderers/styles, synthetic files, isolated Edge profile."""
import functools
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import unittest

from memorynet.paths import find_edge
from tests.edge_flags import HEADLESS

SOURCE = pathlib.Path(__file__).resolve().parents[1] / 'memorynet/webui'


def prepare(root):
    """Only suppress service startup; exercise the complete production rendering and file-card code."""
    for name in ('style.css', 'files.js'):
        shutil.copyfile(SOURCE / name, root / name)
    shutil.copytree(SOURCE / 'file-icons', root / 'file-icons')
    (root / 'vendor').mkdir()
    shutil.copyfile(SOURCE / 'vendor/office-preview.js', root / 'vendor/office-preview.js')
    app, marker, _ = (SOURCE / 'app.js').read_text(encoding='utf-8').rpartition('(async function start() {')
    if not marker:
        raise AssertionError('Window startup marker changed')
    (root / 'app.js').write_text(app, encoding='utf-8')
    (root / 'index.html').write_text(PAGE, encoding='utf-8')


class ChatDisplayTests(unittest.TestCase):
    def test_delivery_tool_description_limits_handoffs_to_finished_takeaways(self):
        from memorynet.deliveries import TOOL
        self.assertEqual(TOOL['description'],
            '只用来交给用户需要拿走的成品，写进本轮交付文件夹，结束后作为附件交给用户；'
            '测试数据、实测记录、检查结果写在回复里或者留在项目里，不做成交付文件。'
            '只写文件名，不写项目路径。文本用 utf-8，PDF、Word 等二进制用 base64。')

    def test_wrap_images_compact_cards_and_actions_at_wide_and_narrow_widths(self):
        edge = find_edge()
        if not edge:
            self.skipTest('没有 Edge，无法执行聊天显示检查')
        with tempfile.TemporaryDirectory(prefix='leswi-chat-display-') as folder:
            root = pathlib.Path(folder)
            prepare(root)
            finished, results = threading.Event(), []

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_GET(self):
                    if self.path.startswith('/api/file/11/3'):
                        raw = b'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="120"><rect width="640" height="120" fill="#edf3ef"/></svg>'
                        self.send_response(200)
                        self.send_header('Content-Type', 'image/svg+xml')
                        self.send_header('Content-Length', str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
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
            try:
                with (root / 'edge.log').open('wb') as log:
                    process = subprocess.Popen([edge, *HEADLESS, '--no-first-run', '--disable-extensions',
                        '--disable-background-networking', '--window-size=1100,960',
                        '--user-data-dir=' + str(root / 'profile'),
                        f'http://127.0.0.1:{server.server_port}/'], stdout=log, stderr=log)
                    try:
                        self.assertTrue(finished.wait(45), '聊天显示检查未回传结果')
                        self.assertEqual(len(results), 1, results)
                        self.assertTrue(results[0].get('ok'), results)
                        self.assertGreaterEqual(results[0]['checks'], 100, results)
                        print('CHAT_DISPLAY_OK:', results[0]['checks'], 'browser assertions')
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


PAGE = r'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>聊天显示小修 · 示例验收</title>
<link rel="stylesheet" href="style.css"><style>
#app { justify-content:center; } #main { flex:none; width:820px; max-width:100%; }
#topbar { border-bottom:1px solid var(--line); } #topbar small { color:var(--muted); }
#thread { max-width:100%; } #result { display:none; }
</style></head><body><div id="app"><main id="main">
<header id="topbar"><b>聊天显示 · 示例内容</b><small>长代码 / 完整图片 / 紧凑文件卡片</small></header>
<div id="scroller"><div id="thread"></div></div></main></div>
<div id="viewer" hidden><img id="viewerImg" alt="原图"></div><div id="toast" hidden></div><pre id="result"></pre>
<script>window.ProgressUI = {timing: () => ''};</script><script src="app.js"></script><script src="files.js"></script>
<script>
const svg = (w, h, text) => 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
  <rect x="2" y="2" width="${w-4}" height="${h-4}" rx="12" fill="#edf3ef" stroke="#6c9b85" stroke-width="4"/>
  <path d="M16 16h40M16 16v40M${w-16} ${h-16}h-40M${w-16} ${h-16}v-40" fill="none" stroke="#52836b" stroke-width="4"/>
  <text x="${w/2}" y="${h/2}" text-anchor="middle" dominant-baseline="middle" font-family="sans-serif" font-size="${Math.min(w,h)/9}" fill="#395d4b">${text}</text></svg>`);
S = {life:false, members:[{id:'gpt', label:'GPT', avatar:svg(26,26,'G')}], avatar_members:[]};
const requests = [];
const realFetch = window.fetch.bind(window);
let failSave = false;
window.fetch = async (url, options) => {
  const path = new URL(url, location.href).pathname;
  if (path === '/api/do/save_file' || path === '/api/do/open_file' || path === '/api/do/copy_file') {
    requests.push({path, ...JSON.parse(options.body)});
    return new Response(JSON.stringify(failSave ? {error:'示例错误'} : {ok:true}), {status:failSave ? 500 : 200});
  }
  if (path === '/api/file/11/1' && new URL(url, location.href).searchParams.get('download') === '1') {
    return new Response('# 原件\n  内容保留', {headers:{'Content-Type':'text/markdown; charset=utf-8'}});
  }
  if (path === '/api/file/11/2') return new Response(JSON.stringify({kind:'docx', blocks:[['p','Word 正文']]}));
  if (path.startsWith('/api/file/')) return new Response('<script>not executable</' + 'script>\n这是完整的预览正文');
  return realFetch(url, options);
};
const file = (name, index, preview='', size=1536) => ({name, original:11, index, size, preview,
  url:'/api/file/11/' + index + '?t=demo', download_url:'/api/file/11/' + index + '?space=demo&download=1&file_key=fixture'});
const longName = '这是一份文件名很长但仍能查看完整名称的使用说明.md';
const files = [file('使用说明.md',1,'text'), file('设计文档.docx',2,'office'), file('界面示意.png',3,'image',28500),
               file(longName,4,'text',3800), file('参考资料.pdf',5,'',92000), file('配置.json',6,'text',420)];
const code = 'const destination = "C:/project/' + 'very_long_directory_name/'.repeat(8) + 'file.txt";\n'
  + '    console.log("缩进和原文字不变，只做视觉换行");\n' + 'x'.repeat(240);
const codeMessage = messageEl({id:1,member:'gpt',text:'代码块换成浅色，长行在聊天里自动换行：\n```js\n'+code+'\n```'});
const picMessage = messageEl({id:2,member:'gpt',text:'横向截图和竖图都完整显示，下面的按钮可以换行：',files:[
  {...file('横向截图.svg',7),image:true,url:svg(960,237,'横向截图 · 四角完整可见')},
  {...file('竖向图.svg',8),image:true,url:svg(180,420,'完整竖图')}
],gallery:[{id:1,task:1,subject:'画廊示例',version:1,full:true,days_left:20,url:svg(400,120,'画廊按钮也不截断')}]});
const deliveryMessage = messageEl({id:3,member:'gpt',text:'做好需要拿走的成品放在这里，点击文件名打开：',files});
const userMessage = messageEl({id:4,member:null,text:'用户上传的文件也保持整齐。',files:[file('我上传的资料.pdf',1)]});
const history = document.createElement('div'); history.id = 'histList';
history.append(messageEl({id:5,member:'gpt',text:'历史图片也按自然比例缩小：',files:[
  {...file('历史竖图.svg',9),image:true,url:svg(180,420,'历史竖图')},
  {...file('历史横图.svg',10),image:true,url:svg(420,120,'历史横图')}
]}));
const pastedMessage = messageEl({id:6,member:null,text:'用户贴的图只显示一次。',files:[{...file('粘贴的图片1.png',2),image:true,url:svg(200,120,'贴图')}]});
const group = messageEl({id:7,member:null,text:'三张截图',files:[
  {...file('第一张.svg',11),image:true,url:svg(1100,640,'横图')},
  {...file('第二张.svg',12),image:true,url:svg(500,720,'竖图')},
  {...file('第三张.svg',13),image:true,url:svg(220,820,'长竖图')}
]});
$('thread').append(codeMessage,picMessage,deliveryMessage,userMessage,pastedMessage,group,history);
$('viewer').onclick = () => $('viewer').hidden = true;
// Image cards use same-origin synthetic file responses, never application records.
const frame = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
const wait = async fn => { for (let i=0;i<100;i++) { if(fn()) return; await new Promise(r=>setTimeout(r,10)); } throw new Error('等待界面超时'); };
window.chatDisplayCheck = async () => {
  let checks = 0;
  const check = (ok, why) => { checks++; if(!ok) throw new Error(why); };
  const handover = '复审需修改。\n\n- **补实测**\n- <em>原样引用</em>';
  const saved = messageEl({id:99,member:'gpt',text:'已交接。',handoff_detail:handover}, true);
  const details = saved.querySelector('.handoff-detail');
  check(details?.querySelector('summary').textContent === '查看交接内容' && !details.open, '历史回复没有默认折叠的交接详情');
  details.querySelector('summary').click();
  check(details.open && details.querySelector('li strong')?.textContent === '补实测'
    && details.textContent.includes('<em>原样引用</em>') && !details.querySelector('em'), '交接详情展开或安全排版有问题');
  const live = messageEl({id:100,member:'gpt',text:'已交接。'});
  addHandoffDetail(live, handover); addHandoffDetail(live, handover);
  check(live.querySelectorAll('.handoff-detail').length === 1, '实时交接详情漏加或重复加');
  await Promise.all([...document.querySelectorAll('.pics img')].map(i => i.decode()));
  await frame(); // Native closed-details content visibility settles on the next layout frame.
  const pre = codeMessage.querySelector('pre');
  check(pre.textContent === code, '代码原文或缩进改变');
  check(getComputedStyle(pre).whiteSpace === 'pre-wrap', '代码未启用视觉换行');
  check(getComputedStyle(pre).backgroundColor === 'rgb(15, 15, 16)', '代码块不是协调的深底色');
  const copyCode = codeMessage.querySelector('.chat-code-copy');
  let copiedCode;
  Object.defineProperty(navigator, 'clipboard', {configurable:true, value:{
    writeText: async text => { copiedCode = text; }
  }});
  check(copyCode?.tagName === 'BUTTON' && copyCode.textContent === '复制', '代码块没有复制按钮');
  copyCode.click();
  await wait(() => $('toast').textContent === '已复制');
  check(copiedCode === code && pre.textContent === code, '复制的内容缺字、含按钮文字或更改了原有缩进');
  const cards = [...deliveryMessage.querySelectorAll('.file-card')];
  check(cards.length === 6, '多个文件没有全部显示');
  check(cards.map(card=>card.querySelector('.file-format-icon')?.dataset.format).join() ===
    'markdown,word,image,markdown,pdf,file', '聊天附件没有显示对应格式的图标或通用图标');
  for (const [card, asset] of [[cards[0], 'markdown.svg'], [cards[1], 'docx.svg']]) {
    const logo = card.querySelector('img.file-format-icon');
    check(logo?.getAttribute('src') === '/file-icons/' + asset && !logo.draggable, '聊天附件未使用本地图标或拖动的是图标');
    await logo.decode();
  }
  const markdown = cards[0].querySelector('img.file-format-icon');
  check(getComputedStyle(markdown).filter === 'invert(1)', '深色主题下 Markdown 图标应为浅色');
  document.documentElement.dataset.theme = 'light';
  check(getComputedStyle(markdown).filter === 'none', '浅色主题下 Markdown 图标应为黑色');
  delete document.documentElement.dataset.theme;
  for (const card of cards) {
    const open = card.querySelector('.file-card-open'), actions = card.querySelector('.file-card-actions');
    check(open.tagName === 'BUTTON' && !card.querySelector('a, details'), '文件仍会跳转到内部地址');
    check(open.firstElementChild.getAttribute('aria-hidden') === 'true', '格式图标重复朗读文件类型');
    check(open.textContent.includes('· '), '文件名和大小未放在同一行');
    check([...actions.querySelectorAll('button')].map(b=>b.textContent).join('|') === '复制文件|打开|▾|用默认软件打开|在文件夹中显示|另存为', '复制文件、打开和下拉操作位置不正确');
    check([...actions.querySelectorAll(':scope > button')].every(b=>b.checkVisibility()) && actions.querySelector('.file-card-menu').hidden, '主操作不可见或菜单默认展开');
    check(card.getBoundingClientRect().height <= 84, '卡片过高');
  }
  check(cards[3].querySelector('.file-card-open').title === longName, '长文件名无法查看完整名称');

  for (let i = 0; i < cards.length; i++) {
    const header = cards[i].querySelector('.file-card-open'), data = new DataTransfer();
    const event = new DragEvent('dragstart', {bubbles:true, cancelable:true, dataTransfer:data});
    header.dispatchEvent(event);
    check(header.draggable && !event.defaultPrevented &&
      data.types.includes(FileCards.dragType) && data.types.includes('downloadurl'),
      'File-card drag must stay active and provide both attachment types: ' + files[i].name);
  }

  const transfer = new DataTransfer(), fileHeader = cards[0].querySelector('.file-card-open');
  fileHeader.dispatchEvent(new DragEvent('dragstart', {bubbles:true, dataTransfer:transfer}));
  check(fileHeader.draggable && transfer.types.includes(FileCards.dragType) &&
    transfer.getData('DownloadURL') === 'application/octet-stream:使用说明.md:' + new URL(files[0].download_url, location.href),
    '拖动没有携带文件名和单文件下载地址');
  const dragged = await FileCards.draggedFile(transfer.getData(FileCards.dragType));
  check(dragged.name === '使用说明.md' && dragged.type === 'text/markdown' &&
    await dragged.text() === '# 原件\n  内容保留', '拖进聊天的原始文件名、类型或内容不正确');
  let rejected = false;
  try { await FileCards.draggedFile(JSON.stringify({name:'使用说明.md',url:'https://example.invalid/api/file/11/1'})); }
  catch (_) { rejected = true; }
  check(rejected, '聊天接受了外部伪造的文件卡片');
  const userCards = userMessage.querySelector('.file-cards');
  check(userCards.parentElement === userMessage.firstElementChild, '用户附件挤到正文容器外侧');
  FileCards.mount(deliveryMessage, files);
  check(deliveryMessage.querySelectorAll('.file-card').length === 6, '重复挂载产生重复卡片');
  check(!picMessage.querySelector('.file-card') && !pastedMessage.querySelector('.file-card'), '已显示的图片又重复成文件卡片');
  check(getComputedStyle(pastedMessage.querySelector('figcaption')).visibility === 'hidden', '用户自己贴的图默认露出按钮');
  const bad = document.createElement('div');
  FileCards.mount(bad, [{...file('危险.txt',1),url:'https://example.invalid/api/file/11/1'}, {name:'待上传.txt'}]);
  check(!bad.querySelector('a, button'), '非法地址或待上传附件变成可点击入口');
  for (const width of [820,360,240]) {
    $('main').style.width = width + 'px'; await frame();
    const tiles = [...group.querySelectorAll('.picture-tile')].map(tile => tile.getBoundingClientRect());
    check(tiles.length === 3 && tiles.every(t => Math.abs(t.width - tiles[0].width) <= 1),
          width + ': 混合尺寸截图没有等宽排列');
    check(Math.abs(tiles[0].top - tiles[1].top) <= 1, width + ': 同条消息的前两张截图没有并排');
    check(width !== 820 || Math.abs(tiles[0].top - tiles[2].top) <= 1, '宽窗口的第三张图单独掉到下一排');
    check(tiles.every(t => t.right <= $('scroller').getBoundingClientRect().right + 1), width + ': 图片格子超出聊天区');
    check(pre.scrollWidth <= pre.clientWidth + 1, width + ': 代码横向溢出');
    const copyRect = copyCode.getBoundingClientRect(), preRect = pre.getBoundingClientRect();
    check(copyRect.right <= preRect.right && copyRect.left >= preRect.left && copyRect.top >= preRect.top
      && copyRect.bottom <= preRect.top + parseFloat(getComputedStyle(pre).paddingTop), width + ': 复制按钮遮住代码');
    check($('scroller').scrollWidth <= $('scroller').clientWidth + 1, width + ': 聊天区横向溢出');
    for (const img of document.querySelectorAll('.pics img')) {
      const style = getComputedStyle(img), rect = img.getBoundingClientRect();
      const innerWidth = rect.width - parseFloat(style.borderLeftWidth) - parseFloat(style.borderRightWidth);
      const innerHeight = rect.height - parseFloat(style.borderTopWidth) - parseFloat(style.borderBottomWidth);
      check(style.objectFit === 'contain', width + ': 图片被裁掉');
      check(Math.abs(innerWidth / innerHeight - img.naturalWidth / img.naturalHeight) < 0.04,
            width + ': 图片盒子不是自然比例，出现宽白边 ' + img.alt);
      check(rect.height <= (img.closest('#histList') ? 150 : 240) + 1,
            width + ': 图片未按最大高度缩小');
      check(!img.closest('#histList') || rect.width <= 150,
            width + ': 历史缩略图超过 150');
      check(rect.right <= $('scroller').getBoundingClientRect().right, width + ': 图片超宽');
      const tile = img.closest('.picture-tile')?.getBoundingClientRect();
      if (tile) check(rect.height <= tile.height && rect.width <= tile.width, width + ': 图片在格子内被裁切');
    }
    for (const b of picMessage.querySelectorAll('figcaption button')) {
      const r=b.getBoundingClientRect(), parent=b.closest('figure').getBoundingClientRect();
      check(r.left >= parent.left-1 && r.right <= parent.right+1, width + ': 图片按钮截断');
    }
    const firstRect=cards[0].getBoundingClientRect();
    for (const card of cards) {
      const r=card.getBoundingClientRect(), name=card.querySelector('.file-card-name').getBoundingClientRect(), size=card.querySelector('.file-card-size').getBoundingClientRect();
      const icon=card.querySelector('.file-format-icon').getBoundingClientRect();
      check(Math.abs(r.width-firstRect.width)<1, width + ': 多文件卡片宽度不齐');
      check(Math.abs(name.top-size.top)<4, width + ': 文件名和大小不在一行');
      check(icon.width>=24 && icon.right<=name.left && name.right<=size.left, width + ': 格式图标挤占文件名或大小');
      check(card.scrollWidth<=card.clientWidth+1, width + ': 文件卡片横向溢出');
    }
  }
  $('main').style.width='820px'; await frame();
  group.querySelectorAll('.picture-tile')[1].click();
  check(!$('viewer').hidden && $('viewerImg').alt === '第二张.svg', '点击组内缩略图没有打开对应图片');
  $('viewer').querySelector('[data-v="close"]').click();
  const first=cards[0], actions=first.querySelector('.file-card-actions');
  const [copy, view, more]=actions.querySelectorAll(':scope > button');
  const save=actions.querySelector('.file-card-menu button:last-child');
  const originalURL = location.href;
  await first.querySelector('.file-card-open').onclick(); await frame();
  let reader = $('filePreview');
  check(reader && location.href === originalURL, '点击文件名未留在软件内');
  check(reader.querySelector('article').textContent.includes('<script>not executable'), '文本预览未保留原文');
  check(!reader.querySelector('script') && !reader.querySelector('a[href*="/api/file/"]'), '预览执行了正文或暴露内部链接');
  check(getComputedStyle(reader.querySelector('article')).fontSize === '16px', '正文没有阅读字号');
  check(reader.querySelector('[data-file-meta]').textContent.startsWith('MD · '), '预览没有显示类型和大小');
  reader.querySelector('[data-close]').click();
  check(!$('filePreview') && document.activeElement === first.querySelector('.file-card-open'), '关闭预览未恢复入口焦点');
  await view.onclick();
  check($('filePreview'), '显式预览按钮失效');
  dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  check(!$('filePreview'), 'Esc 未关闭预览');
  await copy.onclick();
  check(requests.at(-1).path==='/api/do/copy_file' && requests.at(-1).original===11 &&
    requests.at(-1).index===1 && $('toast').textContent.includes('已复制文件'), '复制文件没有请求本机剪贴板或未反馈');
  more.click(); check(!actions.querySelector('.file-card-menu').hidden, '无法展开文件菜单');
  await save.onclick();
  check(requests.at(-1).original===11 && requests.at(-1).index===1 && !requests.at(-1).open_after, '保存参数改变');
  failSave=true; more.click(); await save.onclick(); failSave=false;
  check(first.querySelector('.file-card-error').textContent.includes('示例错误') && !save.disabled, '保存错误未显示或按钮没恢复');
  first.querySelector('.file-card-error').textContent='';
  const imageCard=cards[2];
  await imageCard.querySelector('.file-card-open').onclick();
  await wait(()=>$('filePreview')?.querySelector('img'));
  await $('filePreview').querySelector('img').decode();
  check($('filePreview').querySelector('img').naturalWidth===640, '图片预览未加载完整原图');
  for (const width of [360,240]) {
    $('main').style.width=width+'px'; await frame();
    check(imageCard.scrollWidth<=imageCard.clientWidth+1, width+': 文件卡片横向溢出');
    const r=imageCard.querySelector('.file-card-actions button').getBoundingClientRect(), parent=imageCard.getBoundingClientRect();
    check(r.left>=parent.left && r.right<=parent.right, width+': 文件操作被裁切');
  }
  $('filePreview').querySelector('[data-close]').click();
  $('main').style.width='820px'; await frame();
  await cards[1].querySelector('.file-card-open').onclick();
  reader = $('filePreview');
  check(reader.querySelector('.file-office').textContent.includes('Word 正文'), 'Office 文件未在应用里显示正文');
  check(requests.at(-1).path==='/api/do/save_file', '点击 Office 文件自动启动了外部程序');
  reader.querySelector('[data-close]').click();
  cards[1].querySelector('[aria-expanded]').click(); await cards[1].querySelector('.file-card-menu button').onclick();
  check(requests.at(-1).path==='/api/do/open_file' && requests.at(-1).index===2, 'Office 文件未保留显式的系统打开');
  picMessage.querySelector('.pics img').click();
  check(!$('viewer').hidden && $('viewerImg').src===picMessage.querySelector('.pics img').src, '图片点击查看原图失效');
  // The viewer pages through the pictures beside it and zooms (user 2026-11-17).
  const all = [...$('thread').querySelectorAll('.pics img')], bar = $('viewer').querySelector('[data-viewer-bar]');
  check(bar && bar.querySelector('[data-v="count"]').textContent === `1 / ${all.length}`, '查看器没有显示第几张');
  check(bar.querySelector('[data-v="prev"]').disabled, '第一张还能往前翻');
  dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight'}));
  check($('viewerImg').src === all[1].src && bar.querySelector('[data-v="count"]').textContent.startsWith('2 /'), '右方向键没有翻到下一张');
  bar.querySelector('[data-v="in"]').click();
  check($('viewerImg').style.transform.includes('scale(1.5)') && bar.querySelector('[data-v="zoom"]').textContent === '150%', '放大按钮无效');
  $('viewer').dispatchEvent(new WheelEvent('wheel', {deltaY:100, clientX:10, clientY:10, cancelable:true}));
  check(bar.querySelector('[data-v="zoom"]').textContent === '125%', '滚轮缩小无效');
  bar.querySelector('[data-v="next"]').click();
  check($('viewerImg').src === all[2].src && !$('viewerImg').style.transform, '翻页后没有恢复原大小');
  for (let i = 0; i < 10; i++) bar.querySelector('[data-v="out"]').click();
  check(bar.querySelector('[data-v="zoom"]').textContent === '100%', '能缩到比原样还小');
  dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}));
  check($('viewer').hidden, 'Esc 没有关掉查看器');
  // Large landscape/portrait pictures keep margins; closing stays reachable even above a zoomed image.
  const topClose = $('viewer').querySelector('.viewer-close');
  check(topClose && topClose.getAttribute('aria-label') === '关闭图片', '右上角关闭按钮缺失或没有中文名称');
  const large = new Image(); large.alt = '留边检查.png';
  for (const [w,h] of [[2400,1600],[1600,2400]]) {
    large.src = svg(w,h,'留边检查'); await large.decode(); Viewer.open(large);
    await $('viewerImg').decode(); await wait(() => getComputedStyle($('viewerImg')).transform === 'none'); await frame();
    const r = $('viewerImg').getBoundingClientRect(), c = topClose.getBoundingClientRect();
    check(r.width <= innerWidth * .8 + 1 && r.height <= innerHeight * .8 + 1, '原图超过窗口的八成');
    check(r.left >= innerWidth * .1 - 1 && r.right <= innerWidth * .9 + 1
      && r.top >= innerHeight * .1 - 1 && r.bottom <= innerHeight * .9 + 1, '图片四周没有留边');
    check(Math.abs(r.width / r.height - w / h) < .01, '留边改变了图片比例');
    check(c.width >= 48 && c.height >= 48 && c.top >= 0 && c.top <= 20
      && innerWidth - c.right >= 0 && innerWidth - c.right <= 20, '右上角关闭按钮不够大或偏离窗口右上角');
    for (let i = 0; i < 6; i++) bar.querySelector('[data-v="in"]').click();
    check(document.elementFromPoint(c.x+c.width/2,c.y+c.height/2) === topClose, '放大图片遮住右上角关闭按钮');
    topClose.click(); check($('viewer').hidden, '右上角按钮没有关闭看图层');
  }
  picMessage.querySelector('.pics img').click();
  bar.querySelector('[data-v="close"]').click();
  check($('viewer').hidden, '底部关闭按钮失效');
  picMessage.querySelector('.pics img').click();
  await wait(() => getComputedStyle($('viewerImg')).transform === 'none'); await frame();
  const backdrop = document.elementFromPoint(4,innerHeight/2);
  check(backdrop === $('viewer'), '留边没有露出可点击的黑底');
  backdrop.click(); check($('viewer').hidden, '点黑底没有关闭看图层');
  // B layout: no decorative timeline; the avatar stays distinct, to the left of the readable message.
  const line = getComputedStyle($('thread'), '::before');
  const av = picMessage.querySelector('.who > .av').getBoundingClientRect();
  check(line.display === 'none' && av.width === 30 && av.height === 30 && av.right <= picMessage.getBoundingClientRect().left, '成员头像没有按 B 布局放在正文左侧');
  const knot = getComputedStyle(userMessage, '::before');
  check(knot.display === 'none' && userMessage.querySelector('.bubble').checkVisibility(), '用户消息不可见或仍显示旧竖线节点');
  $('viewer').hidden=true;
  picMessage.querySelector('[data-save]').click(); await wait(()=>requests.at(-1).index===7);
  check(requests.at(-1).original===11, '图片另存按钮参数错误');
  check(FileCards.sizeLabel(12)==='12 字节' && FileCards.sizeLabel(1048576)==='1.0 MB', '文件大小格式改变');
  $('scroller').scrollTop=0;
  return {ok:true,checks};
};
if (!new URLSearchParams(location.search).has('demo')) {
  window.chatDisplayCheck().catch(e=>({ok:false,error:e.stack})).then(async result=>{
    $('result').textContent=JSON.stringify(result); await realFetch('/result',{method:'POST',body:JSON.stringify(result)});
  });
}
</script></body></html>'''


if __name__ == '__main__':
    unittest.main()
