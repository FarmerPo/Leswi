'use strict';

const $ = id => document.getElementById(id);
const main = document.querySelector('main');
const input = $('text');
let token = '';
// Storage is scoped to this temporary HTTPS origin. Only an explicit choice survives tab closure.
try { token = sessionStorage.getItem('phone') || ''; } catch (_) {}
try {
  const saved = JSON.parse(localStorage.getItem('phone'));
  if (saved?.until > Date.now()) token ||= saved.token;
  else localStorage.removeItem('phone');
} catch (_) {}
function rememberPair(restoreMs) {
  try { sessionStorage.setItem('phone', token); } catch (_) {}
  if ($('remember').checked) {
    try { localStorage.setItem('phone', JSON.stringify({token, until: Date.now() + restoreMs, awaitingApproval: true})); }
    catch (_) { $('pairHint').textContent += ' 浏览器不允许保存，关闭页面后需重新申请。'; }
  }
  $('trust').hidden = true;
}
// One tab, one active route. Drafts (including upload objects) never enter persistent storage.
let route, directory = [], threadTitle = '', editing = null, creating = false;
const drafts = new Map(), concealed = new Map();
let cardDrafts = new Map();
let timer, revision, selected = '', roster = [], sending = false, pending, lastSent, online = false;
let fileUrl, lastMessages = '', lastReviews = '', lastRoster = '', generation = 0, failing = 0;
// A short drop reconnects by itself; past this the phone stops and asks, since it cannot tell a dead network from an ended link.
const RETRY_MS = 30000;
const AGAIN = '如需继续，请在电脑的「手机」窗口重新开启配对，再扫新的二维码。';
const ENDED = {
  expired: '授权已满两小时，连接已结束。', pairing: '配对没有在 3 分钟内完成，连接已结束。',
  closed: '电脑上已断开这台手机。', left: '这台手机已退出连接。',
  space: '电脑切换了工作空间或关闭了窗口，连接已结束。', project: '电脑切换了项目，连接已结束。',
  thread: '电脑关闭了已授权的附栏，连接已结束。',
  power: '电脑上成员的最大权限有变化，为安全起见连接已结束。',
};

function element(tag, text, style) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (style) node.className = style;
  return node;
}

function button(label, click, style) {
  const node = element('button', label, style);
  node.type = 'button';
  node.onclick = click;
  return node;
}

function note(text, warning = false) {
  $('note').textContent = text;
  $('note').hidden = !text;
  $('note').classList.toggle('warning', warning);
}

async function request(path, data = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), path === '/document' ? 65000 : (path === '/file' || path === '/send-files') ? 45000 : 12000);
  try {
    const res = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Phone': token},
      body: JSON.stringify({route, ...data}), signal: controller.signal, credentials: 'omit', redirect: 'error'});
    if (res.status === 403) {
      let why = '';
      try { why = (await res.json()).ended || ''; } catch (_) {}
      if (path !== '/pair') reset((ENDED[why] || '授权已失效。') + AGAIN);
      throw new Error('暂时不能连接，请在电脑上重新开启配对。');
    }
    if (!res.ok && path === '/send-files') throw new Error('发送失败，请检查附件格式、大小和成员状态。附件仍保留。');
    if (!res.ok) throw new Error('请求未完成，请检查电脑上的任务状态。');
    return await (path === '/file' ? res.blob() : res.json());
  } catch (e) {
    if (e.name === 'AbortError' || e.name === 'TypeError') throw new Error('未收到电脑回应，请检查网络和电脑上的连接状态。');
    throw e;
  } finally {
    clearTimeout(timeout);
  }
}

function reset(reason) {
  generation++;
  clearTimeout(timer);
  try { sessionStorage.removeItem('phone'); } catch (_) {}
  try { localStorage.removeItem('phone'); } catch (_) {}
  drafts.clear(); cardDrafts.clear(); concealed.clear(); directory = []; route = undefined;
  $('chats').close(); $('directory').replaceChildren(); $('start').replaceChildren();
  threadTitle = selected = ''; input.placeholder = '先选择成员';
  setCorrection(null); note(''); lastSent = null;
  token = ''; online = false; revision = undefined; following = true; savedScroll = 0;
  thumbs.disconnect();
  $('picks').close();
  uploads = []; drawUploads();
  $('actions').close(); $('actions').replaceChildren();
  $('streams').replaceChildren(); $('trust').hidden = true;
  if ($('preview').open) $('preview').close();
  main.hidden = true;
  $('pair').hidden = false;
  $('welcome').textContent = '连接已结束';
  $('guide').textContent = reason;
  $('scope').hidden = true;
  failing = 0;
  for (const id of ['connect', 'cancel', 'code', 'retry', 'repair']) $(id).hidden = true;
  for (const id of ['code', 'pairHint', 'thread', 'tasks', 'reviews', 'space', 'project', 'members', 'filename']) $(id).replaceChildren();
  lastMessages = lastReviews = lastRoster = '';
  roster = [];
  pending = null;
  input.value = '';
}

function awaiting(code) {
  $('welcome').textContent = '在电脑上确认';
  $('guide').textContent = '请把下面的六位配对码输入电脑的「手机」窗口。不要把它发给别人。';
  $('code').textContent = code;
  $('code').hidden = $('cancel').hidden = false;
  $('connect').hidden = $('retry').hidden = $('repair').hidden = true;
  $('cancel').textContent = '取消申请';
  $('pairHint').textContent = '等待电脑授权…';
}

$('connect').onclick = async () => {
  $('connect').disabled = true;
  try {
    const pair = await request('/pair');
    token = pair.token;
    awaiting(pair.code);
    rememberPair(pair.restoreMs);
    poll();
  } catch (e) {
    $('pairHint').textContent = e.message;
    $('connect').disabled = false;
  }
};

// Leaving (or re-pairing) ends the link on the desktop too, so its window offers a new QR code.
async function leave(done = '如需再次连接，请在电脑上开启配对。') {
  generation++;
  clearTimeout(timer);
  $('pairHint').textContent = '正在通知电脑…';
  try { await request('/leave'); }
  catch (_) {
    if (!token) return;  // already ended with a named reason
    return reset('手机已退出，但没收到电脑确认。请在电脑的「手机」窗口点「断开并关闭」，再重新开启配对。');
  }
  reset(done);
}
$('cancel').onclick = () => leave();
$('retry').onclick = () => { failing = 0; $('pairHint').textContent = '正在重试…'; poll(); };
$('repair').onclick = () => leave(AGAIN);
$('link').onclick = () => { if (confirm('断开手机连接？已经发出的工作会继续。')) leave(); };

let uploads = [];
$('closeChats').onclick = () => $('chats').close();
$('switch').onclick = () => {
  if (sending) return note('请等这条消息发出后再切换。');
  $('chatError').textContent = '';
  drawDirectory(); $('chats').showModal();
};
function drawDirectory() {
  $('directory').replaceChildren(...directory.map(group => {
    const section = element('section');
    section.append(element('b', group.space + ' ／ ' + group.project));
    if (group.power.length) section.append(element('p', '最大权限：' + group.power.join('、'), 'warning'));
    const add = (key, title) => {
      const b = button(title, () => switchChat(key));
      b.setAttribute('aria-current', String(key === route));
      section.append(b);
    };
    add(group.key, '主群聊');
    for (const t of group.threads) add(t.key, '附栏：' + t.title);
    if (group.create) section.append(button('＋ 新建对话', async () => {
      if (creating || sending) return;
      creating = true;
      try {
        const result = await request('/new-thread', {route: group.key});
        if (token && $('chats').open && online) switchChat(result.key, true);
      } catch (_) { $('chatError').textContent = '未能确认新对话，请检查连接和对话列表（最多 24 个）。'; }
      finally { creating = false; }
    }));
    return section;
  }));
}
function switchChat(next, justCreated = false) {
  if (sending || !online || (creating && !justCreated)) return;
  if (next === route) return $('chats').close();
  drafts.set(route, {text: input.value, uploads, selected, pending, lastSent, editing, cardDrafts});
  const saved = drafts.get(next);
  drafts.delete(next);
  cardDrafts = saved?.cardDrafts || new Map();
  generation++; clearTimeout(timer);
  route = next; revision = undefined; online = false;
  following = true; savedScroll = 0; lastRoster = lastReviews = lastMessages = '';
  $('chats').close(); $('actions').replaceChildren(); thumbs.disconnect();
  for (const id of ['space','project','thread','streams','reviews','tasks','members','start']) $(id).replaceChildren();
  $('board').hidden = $('latest').hidden = true;
  $('space').textContent = '正在切换…';
  roster = []; selected = saved?.selected || ''; pending = saved?.pending; lastSent = saved?.lastSent;
  input.value = saved?.text || ''; uploads = saved?.uploads || [];
  setCorrection(saved?.editing); drawUploads(); note(''); editor();
  $('switch').disabled = input.disabled = true;
  poll();
}
function setCorrection(id) {
  editing = id || null;
  $('correcting').hidden = !editing;
  $('editHint').textContent = editing ? '更正 #' + editing + '，作为新消息发送。原话保留，原附件不重发。' : '';
  $('send').textContent = editing ? '发更正' : '发送';
  input.maxLength = editing ? 6000 - correctionPrefix().length : 6000;
}
function correctionPrefix() { return editing ? '更正 #' + editing + '：' : ''; }
$('cancelEdit').onclick = () => {
  if (sending || !confirm('放弃这次更正和新选的附件？原消息不会改变。')) return;
  pending = null; input.value = ''; uploads = []; drawUploads(); setCorrection(null); editor();
};
function drawUploads() {
  const tray = $('uploads');
  tray.hidden = !uploads.length;
  tray.replaceChildren(...uploads.map(file => {
    const item = button(file.name + ' ×', () => {
      if (sending) return;
      uploads = uploads.filter(f => f !== file);
      pending = null; drawUploads(); editor();
    });
    item.setAttribute('aria-label', '移除 ' + file.name);
    return item;
  }));
}
$('attach').onclick = () => $('picks').showModal();
$('hidePicks').onclick = () => $('picks').close();
for (const id of ['camera', 'photos', 'files']) {
  $(id).onchange = () => {
    const added = [...$(id).files];
    $(id).value = '';
    $('picks').close();
    if (sending || !token || !added.length) return;
    const next = uploads.concat(added);
    if (next.length > 6 || next.reduce((sum, f) => sum + f.size, 0) > 10 * 1024 * 1024 || added.some(f => !f.size)) {
      note('未添加：请选择非空文件，最多 6 个、合计 10 MB。', true); return;
    }
    uploads = next; pending = null; note(''); drawUploads(); editor();
  };
}

async function encodeFile(file) {
  let name = file.name, value = file;
  if (/^image\/(heif|heic|webp|avif)$/i.test(file.type) || /\.(heic|heif|webp|avif)$/i.test(name)) {
    const url = URL.createObjectURL(file);
    try {
      const img = new Image(); img.src = url; await img.decode();
      const canvas = document.createElement('canvas');
      const scale = Math.min(1, 3200 / Math.max(img.naturalWidth, img.naturalHeight));
      canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
      canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
      value = await new Promise(done => canvas.toBlob(done, 'image/jpeg', 0.92));
      if (!value) throw new Error();
      name = name.replace(/\.[^.]+$/, '') + '.jpg';
    } catch (_) { throw new Error('手机无法转换这张照片，请改选 JPEG 或 PNG。'); }
    finally { URL.revokeObjectURL(url); }
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({name, data: reader.result.split(',')[1]});
    reader.onerror = () => reject(new Error('读取附件失败，请重新选择。'));
    reader.readAsDataURL(value);
  });
}

function editorControls() {
  const target = roster.find(m => m.id === selected);
  input.placeholder = target ? '发给 ' + target.label + '…' : roster.length ? '请重新选择成员' : '请在电脑上启用成员';
  $('send').disabled = !target || !online || sending || (!input.value.trim() && !uploads.length);
  $('attach').disabled = sending || !online;
  $('cancelEdit').disabled = sending;
}

function editor() {
  editorControls();
  const keep = $('chat').scrollTop;
  input.style.height = 'auto';
  input.style.height = input.scrollHeight + 2 + 'px';
  if (following) bottom();
  else $('chat').scrollTop = keep;
}

function select(id) {
  selected = id;
  for (const node of $('members').children) node.setAttribute('aria-pressed', String(node.dataset.member === id));
  editor();
}

function members(rows) {
  const key = JSON.stringify(rows);
  if (lastRoster === key) return;
  lastRoster = key;
  roster = rows;
  $('members').replaceChildren(...rows.map(m => {
    const node = button(m.label, () => select(m.id), m.busy ? 'busy' : '');
    node.dataset.member = m.id;
    // Avoid transferring focus during a tap, without intercepting horizontal scrolling.
    node.onmousedown = e => { if (document.activeElement === input) e.preventDefault(); };
    node.ontouchend = e => {
      if (document.activeElement !== input || !e.cancelable || !e.changedTouches.length) return;
      const t = e.changedTouches[0];
      if (document.elementFromPoint(t.clientX, t.clientY) === node) { e.preventDefault(); select(m.id); }
    };
    return node;
  }));
  // Don't silently retarget an existing draft when the recipient becomes unavailable.
  const fallback = editing || input.value || uploads.length ? '' : rows[0]?.id || '';
  select(rows.some(m => m.id === selected) ? selected : fallback);
}

function feedback(message, pass) {
  if (!roster.some(m => m.id === message.member)) return note('这位成员暂不可用。', true);
  const text = (pass ? '验收通过' : '请修改') + '「' + (message.files[0]?.name || message.text.slice(0, 26)) + '」' + (pass ? '。' : '，');
  replaceDraft(text, message.member);
}

function replaceDraft(text, recipient = selected, correction = null) {
  if (sending) return note('正在发送，请稍后再替换草稿。');
  const target = roster.find(m => m.id === recipient);
  const to = target ? '发给 ' + target.label + ' 的' : '';
  const remove = uploads.length ? '，并移除草稿中的 ' + uploads.length + ' 个附件' : '';
  if ((editing || input.value || uploads.length) && !confirm('用' + to + '新消息替换当前草稿' + remove + '？')) return;
  pending = null;
  uploads = []; drawUploads();
  setCorrection(correction);
  input.value = text;
  select(recipient);
  input.focus();
}

function bubble(message, latest) {
  const node = element('article', '', message.member ? '' : 'mine');
  node.dataset.id = message.id;
  if (concealed.get(route)?.has(message.id)) {
    node.append(element('span', '已在此页隐藏', 'muted'), button('恢复消息', () => showOnPage(message.id, true)));
    return node;
  }
  const byline = element('div', '', 'byline');
  const time = new Date(message.created).toLocaleTimeString('zh-CN', {hour: '2-digit', minute: '2-digit', hour12: false});
  byline.append(element('b', message.label), element('time', time));
  attachActions(node, byline, message);
  node.append(byline, message.member ? richMessage(message.text) : element('div', message.text, 'message'));
  if (message.card) node.append(questionCard(message, cardDrafts));
  for (const f of message.files) node.append(fileButton(message.id, f));
  if (latest || message.files.length) addFeedback(node, message);
  return node;
}

function addFeedback(node, message) {
  if (message.member && roster.some(m => m.id === message.member)) {
    const actions = element('div', '', 'feedback');
    if (message.files.length) actions.append(button('回复「通过」', () => feedback(message, true)));
    actions.append(button('提修改意见', () => feedback(message, false)));
    node.append(actions);
  }
}

let following = true, savedScroll = 0;
const chatPane = $('chat');
function bottom() {
  following = true;
  chatPane.scrollTop = chatPane.scrollHeight;
  $('latest').hidden = true;
}
$('latest').onclick = bottom;
chatPane.onscroll = () => {
  if (main.hidden) return;
  following = chatPane.scrollHeight - chatPane.scrollTop - chatPane.clientHeight < 3;
  $('latest').hidden = following;
};
new ResizeObserver(() => {
  if (following && !main.hidden) bottom();
}).observe(chatPane);

// A local display choice only: never remove an original, file, pending task or another tab's history.
function showOnPage(id, visible) {
  if (!concealed.has(route)) concealed.set(route, new Set());
  if (visible) concealed.get(route).delete(id);
  else concealed.get(route).add(id);
  const rows = JSON.parse(lastMessages);
  lastMessages = ''; messages(rows);
}
function messages(rows) {
  const key = JSON.stringify(rows);
  if (lastMessages === key) return;
  lastMessages = key;
  // Retain only drafts for still-open, unchanged cards in this conversation's 30-message window.
  for (const [id, draft] of cardDrafts) {
    const row = rows.find(m => m.id === id);
    if (row?.card?.state !== 'open' || draft.key !== JSON.stringify(row.card)) cardDrafts.delete(id);
  }
  const thread = $('thread');
  const existing = new Map([...thread.children].map(el => [el.dataset.id, el]));
  const top = chatPane.getBoundingClientRect().top;
  const anchor = !following && [...thread.children].find(el => el.getBoundingClientRect().bottom > top);
  const offset = anchor ? anchor.getBoundingClientRect().top : 0;
  $('start').textContent = '这里是这个空间主群聊最近 30 条消息和附件，可能含其他项目；上方进度、停止和验收只限「'
    + $('project').textContent + '」的主群聊。' + (rows.length ? '' : '选一位成员，发出第一条消息。');
  if (threadTitle) $('start').textContent = '附栏最近 30 条消息和附件，可能含其他项目。开工和验收请在电脑处理。'
    + (rows.length ? '' : '发出第一条消息后，电脑会显示这个附栏。');
  const lastReply = [...rows].reverse().find(m => m.member && !concealed.get(route)?.has(m.id));
  const keep = new Set();
  const nodes = rows.map(m => {
    const stamp = JSON.stringify([m, !!concealed.get(route)?.has(m.id)]), old = existing.get(String(m.id));
    if (old && old.stamp === stamp) {
      keep.add(old);
      const actions = old.querySelector('.feedback');
      if (actions) actions.hidden = !m.files.length && m !== lastReply;
      else if (m === lastReply) addFeedback(old, m);
      return old;
    }
    const next = bubble(m, m === lastReply);
    next.stamp = stamp;
    return next;
  });
  for (const node of existing.values()) if (!keep.has(node)) {
    node.querySelectorAll('.file').forEach(el => thumbs.unobserve(el));
    node.remove();
  }
  nodes.forEach((node, i) => { if (thread.children[i] !== node) thread.insertBefore(node, thread.children[i] || null); });
  if (anchor) {
    const same = nodes.find(el => el.dataset.id === anchor.dataset.id);
    if (same) chatPane.scrollTop += same.getBoundingClientRect().top - offset;
  }
}

function streams(rows) {
  const container = $('streams');
  const active = new Set(rows.map(r => r.id));
  for (const node of [...container.children]) if (!active.has(node.dataset.run)) node.remove();
  for (const r of rows) {
    let node = [...container.children].find(el => el.dataset.run === r.id);
    if (!node) {
      node = element('article'); node.dataset.run = r.id;
      node.append(element('strong', r.label + ' 正在回复…', 'muted'), element('div', '', 'message'));
      container.append(node);
    }
    if (node.lastChild.textContent !== r.text) node.lastChild.textContent = r.text;
  }
}

async function decide(path, body, question) {
  if (!confirm(question)) return;
  const from = route;
  try {
    await request(path, body);
    if (from !== route) return;
    note(path === '/review' ? '验收结果已提交。' : path === '/build' ? '开工申请已处理。' : '已请求停止。');
    poll();
  } catch (e) { if (from === route) note(e.message, true); }
}

function board(state) {
  $('board').hidden = !state.tasks.length && !state.reviews.length && !state.builds.length && !state.waiting;
  $('waiting').hidden = !state.waiting;
  const tasks = $('tasks');
  const active = new Set(state.tasks.map(t => t.id));
  for (const child of [...tasks.children]) if (!active.has(child.id)) child.remove();
  state.tasks.forEach((task, i) => {
    let node = $(task.id);
    if (!node) {
      node = element('div', '', 'task');
      node.id = task.id;
      const row = element('div', '', 'row');
      row.append(element('strong'), element('span'), button('停止', () => decide('/stop', {id: task.id}, '停止这项工作？')));
      node.append(row, element('p'));
      tasks.insertBefore(node, tasks.children[i] || null);
    }
    node.querySelector('strong').textContent = task.label + '　' + task.status;
    node.querySelector('span').textContent = Math.floor(task.seconds / 60) + ':' + String(task.seconds % 60).padStart(2, '0');
    node.querySelector('button').disabled = task.stopping;
    const detail = node.querySelector('p');
    const text = task.title + '　' + task.detail;
    if (detail.textContent !== text) detail.textContent = text;
  });
  const key = JSON.stringify([state.builds, state.reviews]);
  if (key === lastReviews) return;
  lastReviews = key;
  const cards = state.builds.map(card => {
    const section = element('section', '', 'review');
    const scope = card.files.length ? card.files.join('、') : '整个项目';
    const answer = accepted => decide('/build', {id: card.id, accepted},
      accepted ? '允许 ' + card.label + ' 修改「' + state.project + '」？\n范围为' + scope : '取消这次开工申请？');
    section.append(element('b', card.label + ' 申请修改「' + state.project + '」'), element('p', card.task),
      element('p', '修改范围为' + scope, 'muted'), button('同意开工', () => answer(true), 'primary'),
      button('不用', () => answer(false)));
    return section;
  });
  $('reviews').replaceChildren(...cards, ...state.reviews.map(r => {
    const section = element('section', '', 'review');
    const answer = accepted => decide('/review', {run: r.run, index: r.index, round: r.round, accepted},
      accepted ? '确认验收通过？后续工作将继续。' : '确认退回给 ' + r.label + ' 修改？');
    section.append(element('b', r.label + ' 等你验收'), element('p', r.task), element('p', r.delivery),
      button('验收通过', () => answer(true), 'primary'), button('退回修改', () => answer(false)));
    return section;
  }));
}

async function preview(message, file) {
  clearPreview();
  $('filename').textContent = file.name;
  $('content').textContent = '正在读取…';
  $('save').hidden = true;
  $('preview').showModal();
  const turn = fileTurn;
  try {
    const blob = await request('/file', {message, index: file.index, gallery: file.gallery});
    if (turn !== fileTurn || !$('preview').open) return;
    fileUrl = URL.createObjectURL(blob);
    $('save').href = fileUrl;
    $('save').download = file.name;
    $('save').hidden = false;
    if (/\.(pdf|docx)$/i.test(file.name)) {
      await showDocument({message, index: file.index}, turn);
    } else if (blob.type.startsWith('image/')) {
      const img = element('img');
      img.src = fileUrl;
      img.alt = file.name;
      $('content').replaceChildren(img);
    } else if (blob.type.startsWith('text/plain')) {
      const text = await blob.text();
      if (turn === fileTurn) $('content').textContent = text;
    } else {
      $('content').textContent = '请保存文件后在手机上查看。';
    }
  } catch (e) { if (turn === fileTurn) $('content').textContent = e.message; }
}
let fileTurn = 0;
$('dismiss').onclick = () => $('preview').close();
function clearPreview() {
  fileTurn++;
  releasePage();
  if (fileUrl) URL.revokeObjectURL(fileUrl);
  fileUrl = null;
  $('content').replaceChildren();
  $('save').removeAttribute('href');
}
$('preview').onclose = () => { if (!$('preview').open) clearPreview(); };

function offline() {
  if (!main.hidden) savedScroll = chatPane.scrollTop;
  $('picks').close();
  $('chats').close();
  $('actions').close();
  online = false;
  editorControls();
  main.hidden = true;
  $('pair').hidden = false;
  $('welcome').textContent = '正在重连';
  $('guide').textContent = '请检查网络和电脑上的连接状态。若已关闭连接，请重新扫码。';
  $('code').hidden = $('connect').hidden = $('retry').hidden = $('repair').hidden = true;
  $('cancel').hidden = false;
  $('cancel').textContent = '退出连接';
  if ($('preview').open) $('preview').close();
}

function unreachable() {
  offline();
  $('welcome').textContent = '连不上电脑';
  $('guide').textContent = '已经 30 秒没有收到电脑回应。可能是网络断了，也可能电脑已结束这次连接（关闭窗口、切换项目、到期等）。'
    + '请看一下电脑上的「手机」窗口：还连着就点「重试」，已断开就重新配对。';
  $('retry').hidden = $('repair').hidden = false;
}

async function poll() {
  clearTimeout(timer);
  if (!token || document.hidden) return;
  const turn = ++generation;
  let again = true;
  try {
    const state = await request('/state', {since: revision});
    if (turn !== generation) return;
    failing = 0;
    if (state.code) return awaiting(state.code);
    if (!online) {
      // Only shorten a previously opted-in pending record. Reopening never renews a session.
      try {
        const saved = JSON.parse(localStorage.getItem('phone'));
        if (saved?.token === token && saved.awaitingApproval && Number.isFinite(state.restoreMs)) {
          localStorage.setItem('phone', JSON.stringify({token, until: Date.now() + state.restoreMs}));
        }
      } catch (_) {}
    }
    $('pair').hidden = true;
    const resuming = main.hidden;
    main.hidden = false;
    if (resuming && !following) chatPane.scrollTop = savedScroll;
    online = true;
    $('switch').disabled = input.disabled = false;
    route = state.route;
    if (JSON.stringify(directory) !== JSON.stringify(state.directory || [])) {
      directory = state.directory || [];
      if ($('chats').open) drawDirectory();
    }
    threadTitle = directory.flatMap(g => g.threads).find(t => t.key === route)?.title || '';
    $('space').textContent = threadTitle ? '附栏：' + threadTitle : state.space;
    $('project').textContent = (threadTitle ? state.space + ' ／ ' : '') + state.project;
    members(state.members);
    board(state);
    if (state.messages) messages(state.messages);
    streams(state.partials || []);
    if (following) bottom();
    revision = state.revision;
    if (lastSent && state.failed.includes(lastSent)) {
      lastSent = null;
      note('这次发送未能完成，请在电脑查看对应对话。跨项目验收请在电脑处理。', true);
    }
    if (resuming) editor();
    else editorControls();
  } catch (e) {
    if (turn !== generation) return;
    failing ||= Date.now();
    again = Date.now() - failing < RETRY_MS;
    if (!again) return unreachable();
    offline();
    $('pairHint').textContent = e.message;
  } finally {
    if (token && turn === generation && again) timer = setTimeout(poll, online && $('tasks').childElementCount ? 600 : 1500);
  }
}

input.oninput = editor;
$('compose').onsubmit = async e => {
  e.preventDefault();
  if ($('send').disabled || sending) return;
  const raw = input.value.trim(), member = selected;
  const text = correctionPrefix() + raw;
  if (editing && (!raw || text.length > 6000)) return note('请填写更正内容，连同前缀最多 6000 字。', true);
  if (editing && !confirm('把更正作为新消息发给 ' + roster.find(m => m.id === member).label + '？原任务不会自动停止。')) return;
  if (pending?.text !== text || pending.member !== member) {
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('');
    pending = {id, text, member};
  }
  sending = true;
  editor();
  note('');
  try {
    const packet = pending;
    if (uploads.length && !packet.files) {
      const files = [];
      for (const file of uploads) files.push(await encodeFile(file));
      packet.files = files;
    }
    if (packet !== pending || !token) return;
    await request(packet.files ? '/send-files' : '/send', packet);
    if (packet !== pending || !token) return;
    uploads = []; drawUploads();
    lastSent = packet.id;
    pending = null;
    if (input.value.trim() === raw && selected === member) { input.value = ''; setCorrection(null); }
    bottom();
    poll();
  } catch (err) { note(err.message, true); }
  finally { sending = false; editor(); }
};
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) {
    failing = 0;  // back from the lock screen: a fresh short try before asking
    poll();
  } else if (token) {
    generation++;
    clearTimeout(timer);
    offline();
  }
});
window.addEventListener('pagehide', () => {
  if (token) { generation++; clearTimeout(timer); offline(); }
});
window.addEventListener('pageshow', e => { if (e.persisted && token) poll(); });
if (token) {
  $('trust').hidden = true;
  $('connect').hidden = true;
  $('pairHint').textContent = '正在恢复连接…';
  poll();
}
