'use strict';
// Leswi window. Talks only to the local Leswi service (same origin, token in every request).
const TOKEN = new URLSearchParams(location.search).get('t') || '';
const MAX_SHOWN = 150;
const $ = id => document.getElementById(id);
let S = null;                 // state from /api/state
let quotaRows = [], quotaFailed = false;
const typing = {};            // member -> "working" row
const buildProgress = {};
let pending = [];             // uploaded attachments waiting for the next message
const pendingBySpace = new Map();
let pendingHome = null;
const sending = new Map();
const sendWindow = crypto.randomUUID();
let histView = 'all', histOldest = null, histSpaceTurn = 0, histNeedsRefresh = false;

// ----- talking to the service --------------------------------------------------------------------
async function api(path, body, keepalive = false) {
  const opts = { headers: { 'X-Leswi-Token': TOKEN }, keepalive };
  if (body !== undefined) { opts.method = 'POST'; opts.body = JSON.stringify(body); opts.headers['Content-Type'] = 'application/json'; }
  let r;
  try { r = await fetch(path, opts); }
  catch (e) {  // nothing answered at all: Leswi is restarting (an upgrade) or closed
    if (upgrade && upgrade.upgrading) closeOldWindow();
    throw new Error('Leswi 后台没有回应（可能正在升级或已经关闭）');
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || ('出错了（' + r.status + '）'));
  if (path === '/api/do/progress') observeAttentionProgress(data);
  if (path === '/api/do/ping') observeAttentionProgress(data.attention_progress);
  if (path === '/api/state' || path.startsWith('/api/state?')) observeAttentionProgress(data.progress, data.space?.id);
  return data;
}
const act = (name, body = {}) => api('/api/do/' + name, { space: S?.space?.id, ...body });
const actionsIn = space => (name, body = {}) => act(name, { ...body, space });
const spacePath = (path, space = S.space.id) => path + (path.includes('?') ? '&' : '?') + 'space=' + encodeURIComponent(space);
const fileSpace = url => new URL(url, location.href).searchParams.get('space');
// User 2026-12-05: links that leave Leswi open in the system's default browser (their Chrome), not in a bare
// Edge from this app window. Handlers that already chose their own way (member_install) prevent default first.
const openOutside = e => {
  const a = e.target.closest?.('a[target="_blank"][href]');
  if (!a || e.defaultPrevented || (e.type === 'auxclick' && e.button !== 1)) return;
  const url = new URL(a.href, location.href);
  if (!/^https?:$/.test(url.protocol) || url.origin === location.origin) return;
  e.preventDefault();
  act('open_link', {url: url.href}).catch(err => toast(err.message));
};
document.addEventListener('click', openOutside);
document.addEventListener('auxclick', openOutside);

// ----- markdown ----------------------------------------------------------------------------------
function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
function asWritten(s) { return `<span data-i18n-skip>${esc(s)}</span>`; }
function escLines(s) { return esc(s).replace(/\r\n?/g, '\n').replace(/\n/g, '<br>'); }
function inline(s) {
  const codes = [];
  s = s.replace(/`([^`\n]+)`/g, (m, c) => { codes.push(c); return '\u0000' + (codes.length - 1) + '\u0000'; });
  s = s.replace(/\*\*(?=\S)(.+?)(?<=\S)\*\*/g, '<strong>$1</strong>')
       .replace(/__(?=\S)(.+?)(?<=\S)__/g, '<strong>$1</strong>')
       .replace(/(^|[^*\w])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![*\w])/g, '$1<em>$2</em>')
       .replace(/~~(?=\S)(.+?)(?<=\S)~~/g, '<del>$1</del>')
       .replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return s.replace(/\u0000(\d+)\u0000/g, (m, i) => '<code>' + codes[i] + '</code>');
}
function replyBars(source) {
  let rows;
  try { rows = JSON.parse(source); } catch (_) { return ''; }
  if (!Array.isArray(rows) || !rows.length || rows.length > 12 ||
      !rows.every(row => Array.isArray(row) && row.length === 2 && typeof row[0] === 'string' &&
        row[0].trim() && row[0].length <= 48 && Number.isFinite(row[1]) && row[1] >= 0)) return '';
  const max = Math.max(...rows.map(row => row[1]));
  return '<ul class="reply-bars" role="list">' + rows.map(([name, value]) =>
    `<li><span>${esc(name)}</span><span class="reply-bar" aria-hidden="true"><span style="width:${max ? value / max * 100 : 0}%"></span></span><span>${value}</span></li>`
  ).join('') + '</ul>';
}
// User 2026-12-10: simple Mermaid flowcharts read like the official GPT reply - cards in rows joined by arrows -
// without bundling Mermaid. Only drawn when rows-and-arrows says exactly what the edges say; otherwise null and
// the caller keeps the code block.
function replyFlow(source) {
  const lines = source.split('\n').map(l => l.replace(/%%.*$/, '').trim()).filter(Boolean);
  const head = lines.shift()?.match(/^(?:flowchart|graph)\s+(TD|TB|LR)\s*;?$/i);
  if (!head) return null;
  const nodes = new Map(), edges = [];
  const node = token => {
    const m = token.trim().match(/^([\w一-鿿-]+)\s*(\[\(|\(\[|\[\[|\(\(|\[|\(|\{\{|\{|>)?\s*(.*?)\s*(\)\]|\]\)|\]\]|\)\)|\]|\)|\}\}|\})?$/);
    if (!m || !m[2] !== !m[4] || (!m[2] && m[3]) || /[[\](){}]/.test(m[3])) return null;
    const text = m[3].replace(/^"(.*)"$/, '$1');
    if (!nodes.has(m[1])) nodes.set(m[1], {id: m[1], text: text || m[1]});
    else if (text) nodes.get(m[1]).text = text;
    return m[1];
  };
  const arrow = /\s*(--+>|==+>|-\.+->|---+)\s*(?:\|([^|]*)\|)?\s*|\s+--\s+([^-]+?)\s+--+>\s*/g;
  for (const line of lines) {
    if (/^(?:classDef|class|style|linkStyle)\s/.test(line)) continue;
    if (/^(?:subgraph|end|direction|click)\b/.test(line)) return null;
    const statement = line.replace(/;$/, '');
    const links = [...statement.matchAll(arrow)];
    if (links.some(link => link[1] && !/^--+>$/.test(link[1]))) return null;
    const parts = [];
    let start = 0;
    for (const link of links) {
      parts.push(statement.slice(start, link.index));
      start = link.index + link[0].length;
    }
    parts.push(statement.slice(start));
    const labels = links.map(link => (link[2] || link[3] || '').trim());
    if (parts.some(p => !p.trim())) return null;
    const groups = parts.map(p => p.split(/\s*&\s*/).map(node));
    if (groups.flat().some(id => !id)) return null;
    for (let k = 1; k < groups.length; k++)
      for (const from of groups[k - 1]) for (const to of groups[k]) edges.push({from, to, label: labels[k - 1]});
  }
  if (!nodes.size || nodes.size > 16 || !edges.length ||
      new Set(edges.map(({from, to}) => from + ':' + to)).size !== edges.length) return null;
  // rows: longest path from a start node; a cycle has no rows
  const layer = new Map(), into = id => edges.filter(e => e.to === id);
  const place = (id, seen = new Set()) => {
    if (layer.has(id)) return layer.get(id);
    if (seen.has(id)) return NaN;
    seen.add(id);
    const at = Math.max(0, ...into(id).map(e => place(e.from, seen) + 1));
    seen.delete(id); layer.set(id, at); return at;
  };
  for (const id of nodes.keys()) if (Number.isNaN(place(id))) return null;
  const rows = [];
  for (const [id, at] of layer) (rows[at] ||= []).push(nodes.get(id));
  if (rows.some(row => !row || row.length > 4)) return null;
  // one arrow between two rows must stand for every edge there: no skipped rows, all-to-one or one-to-all
  const gaps = [];
  for (let k = 1; k < rows.length; k++) {
    const between = edges.filter(e => layer.get(e.to) === k);
    if (edges.some(e => layer.get(e.to) - layer.get(e.from) !== 1)) return null;
    if (between.length !== rows[k - 1].length * rows[k].length || (rows[k - 1].length > 1 && rows[k].length > 1)) return null;
    const words = [...new Set(between.map(e => e.label))];
    if (words.length > 1) return null;
    gaps.push(words[0] || '');
  }
  const card = n => {
    const [title, ...rest] = n.text.split(/<br\s*\/?>/i);
    return `<li class="reply-flow-card"><strong>${esc(title)}</strong>${rest.length ? `<span>${esc(rest.join(' '))}</span>` : ''}</li>`;
  };
  const across = /LR/i.test(head[1]);
  return `<div class="reply-flow${across ? ' across' : ''}" role="group" aria-label="流程图">` + rows.map((row, k) =>
    (k ? `<div class="reply-flow-arrow" aria-hidden="true">${across ? '→' : '↓'}${gaps[k - 1] ? `<span>${esc(gaps[k - 1])}</span>` : ''}</div>` : '') +
    `<ul class="reply-flow-row" role="list">${row.map(card).join('')}</ul>`).join('') + '</div>';
}
function md(src, picture) {
  const source = String(src || '').replace(/\r\n?/g, '\n');
  const lines = esc(source).split('\n');
  const out = [];
  let i = 0;
  const isList = l => /^\s*(?:[-*+]|\d+[.)])\s+/.test(l);
  const tableCells = l => l.trim().replace(/^\||(?<!\\)\|$/g, '').split(/(?<!\\)\|/).map(c => c.trim());
  const tableStart = index => lines[index]?.includes('|') && lines[index + 1] &&
    tableCells(lines[index + 1]).every(c => /^:?-{2,}:?$/.test(c)) &&
    tableCells(lines[index]).length === tableCells(lines[index + 1]).length;
  const imageLine = /^\s*!\[([^\]\n]*)\]\(attachment:([1-9]\d*)\)\s*$/;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      const start = i;
      const body = []; i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) body.push(lines[i++]);
      if (line.trim() === '```leswi-bars' && i < lines.length) {
        const chart = replyBars(source.split('\n').slice(start + 1, i).join('\n'));
        if (chart) { out.push(chart); i++; continue; }
      }
      if (line.trim() === '```mermaid' && i < lines.length) {
        const flow = replyFlow(source.split('\n').slice(start + 1, i).join('\n'));
        if (flow) { out.push(flow); i++; continue; }
      }
      i++; out.push('<pre><code>' + body.join('\n') + '</code></pre>'); continue;
    }
    if (!line.trim()) { i++; continue; }
    let m = line.match(/^\s*(#{1,6})\s+(.*)$/);
    if (m) { const n = Math.min(m[1].length, 4); out.push(`<h${n}>${inline(m[2])}</h${n}>`); i++; continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out.push('<hr>'); i++; continue; }
    if (/^\s*&gt;/.test(line)) {
      const body = [];
      while (i < lines.length && /^\s*&gt;/.test(lines[i])) body.push(lines[i++].replace(/^\s*&gt;\s?/, ''));
      out.push('<blockquote>' + md2(body.join('\n')) + '</blockquote>'); continue;
    }
    if ((m = line.match(imageLine))) {
      out.push(picture?.(Number(m[2]), m[1]) || (m[1] ? `<p>${m[1]}</p>` : ''));
      i++; continue;
    }
    if (tableStart(i)) {
      const align = tableCells(lines[i + 1]).map(c => c.endsWith(':') ? (c.startsWith(':') ? 'center' : 'end') : 'start');
      const cells = (l, tag) => {
        const values = tableCells(l);
        return align.map((dir, index) => `<${tag} data-align="${dir}"${tag === 'th' ? ' scope="col"' : ''}>${inline((values[index] || '').replace(/\\\|/g, '|'))}</${tag}>`).join('');
      };
      let html = '<div class="md-table"><table><thead><tr>' + cells(line, 'th') + '</tr></thead><tbody>';
      i += 2;
      while (i < lines.length && lines[i].includes('|') && !tableStart(i)) html += '<tr>' + cells(lines[i++], 'td') + '</tr>';
      out.push(html + '</tbody></table></div>'); continue;
    }
    if (isList(line)) {
      // nested lists by indentation
      const stack = []; let html = '';
      while (i < lines.length && (isList(lines[i]) || (lines[i].trim() && /^\s{2,}/.test(lines[i]) && stack.length))) {
        const l = lines[i];
        const lm = l.match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
        if (!lm) { html += '<br>' + inline(l.trim()); i++; continue; }
        const depth = Math.floor(lm[1].replace(/\t/g, '    ').length / 2), tag = /\d/.test(lm[2]) ? 'ol' : 'ul';
        while (stack.length > depth + 1 || (stack.length && stack.length === depth + 1 && stack[stack.length - 1] !== tag)) html += '</li></' + stack.pop() + '>';
        if (stack.length < depth + 1) { while (stack.length < depth + 1) { html += '<' + tag + '>'; stack.push(tag); } }
        else html += '</li>';
        html += '<li>' + inline(lm[3]); i++;
      }
      while (stack.length) html += '</li></' + stack.pop() + '>';
      out.push(html); continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !isList(lines[i]) && !tableStart(i) &&
      !imageLine.test(lines[i]) && !/^\s*(```|#{1,6}\s|&gt;)/.test(lines[i])) para.push(inline(lines[i++]));
    out.push('<p>' + para.join('<br>') + '</p>');
  }
  return out.join('');
}
const md2 = md;

// ----- rendering ---------------------------------------------------------------------------------
function avatar(member, size) {
  const m = S && (S.members.find(x => x.id === member) || S.avatar_members.find(x => x.id === member));
  const src = m ? m.avatar : '/api/avatar/' + encodeURIComponent(member) + '?t=' + encodeURIComponent(TOKEN);
  return `<img class="av" data-av="${esc(member)}" src="${esc(src)}" width="${size}" height="${size}" alt="">`;
}
function color(member) { const m = S && S.members.find(x => x.id === member); return m ? m.color : '#888'; }
function label(member) { const m = S && S.members.find(x => x.id === member); return m ? m.label : (S && S.labels && S.labels[member]) || member; }
function nearBottom() { const s = $('scroller'); return s.scrollHeight - s.scrollTop - s.clientHeight < 120; }
function toBottom() { const s = $('scroller'); s.scrollTop = s.scrollHeight; }

function messageEl(item, compact) {
  const el = messageBody(item, compact);
  if (window.FileCards) FileCards.mount(el, item.files || []);
  addHandoffDetail(el, item.handoff_detail);
  if (item.voice_failure) {
    const failure = document.createElement('div');
    failure.className = 'msg note'; failure.textContent = item.voice_failure;
    el.append(failure);
  }
  return el;
}
function addHandoffDetail(el, text) {
  if (!text || !el || S?.life || el.querySelector('.handoff-detail')) return;
  const detail = document.createElement('details'); detail.className = 'fold handoff-detail';
  detail.innerHTML = `<summary>查看交接内容</summary><div class="md" data-i18n-skip>${md(text)}</div>`;
  el.append(detail);
}
const promptPartNames = {
  role: '角色卡', voice: '原话示例', rules: '身份与陪伴规则', memory: '开场记忆', cross_memory: '跨聊记忆', recent: '近期对话', group: '本轮群聊',
  message: '用户本轮消息', occasion: '主动聊天或串门', tools: '工具说明', schemas: '工具定义',
  stickers: '表情说明', plugins: '技能与插件', visits: '递单与回执', attachments: '附件文字与说明',
  relationship: '关系设置', topics: '话题池', imported: '导入的记忆', user_profile: '对用户的了解',
  delivery: '文件交付说明', fetches: '追加检索材料', tool_history: '工具调用与结果', other: '格式与其余材料',
};

function promptDetails(details) {
  if (!details || !details.parts) return '';
  const rows = Object.entries(promptPartNames).filter(([key]) => Number.isSafeInteger(details.parts[key]) && details.parts[key] > 0);
  if (!rows.length) return '';
  const amount = n => `<span data-i18n-skip>${n.toLocaleString()}</span> <span>字</span>`;
  const peak = rows.reduce((sum, [key]) => sum + details.parts[key], 0);
  const multiple = details.requests > 1;
  const assembled = details.basis === 'assembled';
  const budget = details.budget;
  return `<details class="prompt-details"><summary><span>提示词字数</span> · ${amount(peak)}${multiple ? ' <span>（单次最高）</span>' : ''}</summary>
    <dl>${rows.map(([key, title]) => `<dt>${title}</dt><dd>${amount(details.parts[key])}</dd>`).join('')}</dl>
    ${multiple ? `<div><span>${assembled ? '组装次数' : '请求次数'}</span> <span data-i18n-skip>${Number(details.requests)}</span> · <span>本条合计</span> ${amount(Number(details.total))}</div>` : ''}
    <div><span>${assembled ? '按软件组装的文本统计' : '按请求的文字与工具定义统计'}</span><span>（图片体积不计）</span></div>
    ${Number.isSafeInteger(budget) ? `<div><span>单次软上限</span> ${amount(budget)}${peak > budget ? ' <span>（保留本轮和最近一轮所需内容）</span>' : ''}</div>` : ''}</details>`;
}

function messageBody(item, compact) {
  const el = document.createElement('div');
  if (item.id) el.dataset.messageId = item.id;
  if (item.member === null || item.member === undefined) {
    el.className = 'msg user';
    const [text, names] = splitFiles(item.text);
    const pics = (item.files || []).filter(f => f.image), others = (item.files || []).filter(f => !f.image);
    // a video keeps only its frames (shown as pictures); its note stays in the names line
    const listed = others.map(f => f.name).concat(item.files ? names.match(/[^、：]+（视频，[^）]*）/g) || [] : []);
    el.innerHTML = `<div>${pictures(pics)}<div class="bubble">${esc(text)}</div>`
      + (listed.length ? `<div class="files">附件：${listed.map(esc).join('、')}</div>` : (names && !item.files ? `<div class="files">${esc(names)}</div>` : ''))
      + (item.route && !S?.life ? `<div class="files">${esc(item.route)}</div>` : '')
      + (item.session === 'at_work' ? '<div class="files">在工作群说的</div>' : '')  // kept at home for a companion who was there
      + (compact && item.lane ? `<div class="files">在附栏「${esc(laneTitle(item.lane))}」说的</div>` : '') + '</div>';  // the history lists every lane
    wirePictures(el);
    return el;
  }
  el.className = 'msg ai';
  const replyLines = item.bubbles?.length ? item.bubbles : [item.text];
  const pics = (item.files || []).filter(f => f.image), placed = new Set();
  const picture = (number, caption) => {
    const file = pics[number - 1];
    if (!file || placed.has(file)) return '';
    placed.add(file);
    return pictures([file], caption);
  };
  const helped = (item.joint || []).filter(m => m !== item.member);
  const tag = item.joint ? `合作结论 · ${label(item.member)} 写定` + (helped.length ? `，${helped.map(label).join('、')} 参与` : '')
            : item.session === 'joint' ? '合作结论' : item.session === 'catchup' || item.catchup ? '忙完补看'
            : item.session === 'visit' ? '串门' : item.session === 'at_work' ? '在工作群' : '';  // roadmap 35: said face to face
  el.innerHTML = `<div class="who">${avatar(item.member, 26)}<span class="nm">${esc(label(item.member))}</span>`
    + (tag ? ` <span class="tag">· ${esc(tag)}</span>` : '') + (compact && item.lane ? ` <span class="tag">· 附栏「${esc(laneTitle(item.lane))}」</span>` : '') + (item.model ? ` <span class="when" title="哪个模型版本回答的（只在开发者模式显示）"><span data-i18n-skip>${esc(item.model)}</span></span>` : '') + (compact && item.created ? ` <span class="when">${esc(item.created)}</span>` : '')
    + '</div>' + (item.decision ? '' : replyLines.map(line => `<div class="md${item.bubbles ? ' life-part' : ''}">${md(String(line).replace(/\n?（(?:图片：[^）]*|画了 \d+ 张图，在画廊里)）$/, ''), picture)}</div>`).join(''))
    + pictures(pics.filter(f => !placed.has(f))) + galleryHtml(item.gallery || [])
    + (S && !S.life ? `<div class="reply-timing" data-fetches="${(item.timing && item.timing.fetches) || 0}">${ProgressUI.timing(item.timing)}</div>` : '')
    + promptDetails(item.prompt_details);
  if (item.decision) el.querySelector('.who').after(decisionCard(item));
  if (item.question_card) el.append(questionCard(item));
  wirePictures(el);
  wireGallery(el);
  wireCodeCopies(el);
  return el;
}

function choiceFields(legend, labels, className = '', extra = '', disabled = false) {
  return `<fieldset class="choice-fields ${className}" ${disabled ? 'disabled' : ''}><legend>${legend}</legend>
    ${labels.map(([control, label]) => `<label>${control}${label}</label>`).join('')}${extra}</fieldset>`;
}

let questionCardSpace;
const latestCardUser = new Map();

function questionCard(item) {
  const form = document.createElement('form'), space = S.space.id, call = actionsIn(space);
  form.className = 'question-card';
  form.setAttribute('aria-label', '答题卡');
  form.dataset.questionCard = item.id;
  let card = item.question_card, sendingAnswer = false;
  function draw() {
    const open = card.state === 'open';
    form.innerHTML = card.questions.map((question, index) => {
      const answer = card.answers?.[index];
      const labels = [...question.options, '其他，我自己说'].map((option, i) => [
        `<input type="${question.multiple ? 'checkbox' : 'radio'}" name="q${index}" value="${i}"
          ${answer?.choices.includes(i) ? 'checked' : ''} ${i === question.options.length ? 'data-other-choice' : ''}>`,
        i === question.options.length ? '<span>其他，我自己说</span>' : asWritten(option),
      ]);
      return choiceFields(asWritten(question.question), labels, 'question-options',
        `<textarea rows="2" data-card-other aria-label="其他答案" data-i18n-skip
          placeholder="写下你的答案" ${answer?.other ? '' : 'hidden'}>${esc(answer?.other || '')}</textarea>`, !open);
    }).join('') + (open ? '<button type="submit" class="primary" disabled>提交答案</button>' :
      `<div class="muted" role="status">${card.state === 'answered' ? '已提交' : '已过期'}</div>`);
  }
  function read() {
    return [...form.querySelectorAll('fieldset')].map(fields => {
      const choices = [...fields.querySelectorAll('input:checked')].map(input => Number(input.value));
      const field = fields.querySelector('[data-card-other]');
      field.hidden = !fields.querySelector('[data-other-choice]').checked;
      return { choices, other: field.hidden ? '' : field.value };
    });
  }
  const ready = answers => answers.every((answer, i) => answer.choices.length > 0 &&
    (!answer.choices.includes(card.questions[i].options.length) || answer.other.trim()));
  form.oninput = () => {
    const submit = form.querySelector('button[type=submit]');
    if (submit) submit.disabled = sendingAnswer || !ready(read());
  };
  form.onsubmit = async e => {
    e.preventDefault();
    if (sendingAnswer || card.state !== 'open') return;
    const answers = read();
    if (!ready(answers)) return;
    sendingAnswer = true;
    form.oninput();
    try {
      card = await call('question_answer', {id: item.id, answers});
      draw();
    } catch (error) {
      toast(error.message);
    } finally {
      sendingAnswer = false;
      form.oninput();
    }
  };
  form.cardUserMessage = d => {
    if ((d.lane || '') !== (item.lane || '') || d.id <= card.after || card.state === 'answered') return;
    const answered = d.card_reply?.id === item.id;
    if (!answered && card.state !== 'open') return;
    card = {...card, state: answered ? 'answered' : 'expired'};
    if (answered) card.answers = d.card_reply.answers;
    draw();
  };
  draw();
  const newest = questionCardSpace === space && latestCardUser.get(item.lane || '');
  if (newest) form.cardUserMessage(newest);
  return form;
}

function decisionCard(item) {
  const card = item.decision, space = S.space.id, act = actionsIn(space);
  const el = document.createElement('section');
  el.className = 'decision-card';
  el.dataset.decisionId = item.id;
  const words = text => text ? `<span data-i18n-skip>${escLines(text)}</span>` : '<span>无</span>';
  const section = (text, items) => items?.length
    ? `<ul>${items.map(item => `<li>${words(item)}</li>`).join('')}</ul>` : words(text);
  el.innerHTML = `<header class="team-card-heading"><b>决定卡</b></header>
    <dl><dt>定了什么</dt><dd>${section(card.agreed, card.agreed_items)}</dd>
    <dt>还没定什么</dt><dd>${section(card.open, card.open_items)}</dd>
    <dt>谁去做</dt><dd>${card.steps.length ? `<ul>${card.steps.map(step => `<li>
      <b>${asWritten(label(step['成员']))}</b> ${words(step['做什么'])}
      ${step['验收人'] ? `<div><span>验收人</span> ${asWritten(label(step['验收人']))}</div>` : ''}</li>`).join('')}</ul>` : '<span>无</span>'}</dd></dl>
    <div class="row"><button class="primary" data-confirm-decision>确认</button>
    ${card.steps.length && !S.life ? '<button class="ghost" data-convert-decision>转成接力单</button>' : ''}</div>`;
  updateDecisionCard(el, card);
  for (const [choice, selector] of [['confirm', '[data-confirm-decision]'], ['convert', '[data-convert-decision]']]) {
    const button = el.querySelector(selector);
    if (!button) continue;
    button.onclick = async () => {
      el.querySelectorAll('button').forEach(b => b.disabled = true);
      try {
        const state = await act('decision_answer', { id: item.id, choice });
        Object.assign(card, state);
        if (choice === 'convert' && S.space.id === space && (item.lane || '') !== lane) await openLane(item.lane || '');
      } catch (e) { toast(e.message); }
      finally { updateDecisionCard(el, card); }
    };
  }
  return el;
}
function updateDecisionCard(el, state) {
  const confirm = el.querySelector('[data-confirm-decision]');
  confirm.disabled = state.confirmed;
  confirm.textContent = state.confirmed ? '已确认' : '确认';
  const convert = el.querySelector('[data-convert-decision]');
  if (convert) {
    convert.disabled = state.converted;
    convert.textContent = state.converted ? '已转成接力单' : '转成接力单';
  }
}

function wireCodeCopies(el) {
  for (const code of el.querySelectorAll('.md pre > code')) {
    const pre = code.parentElement;
    const block = document.createElement('div'); block.className = 'chat-code-block';
    const copy = document.createElement('button'); copy.type = 'button'; copy.className = 'chat-code-copy';
    copy.textContent = '复制'; copy.setAttribute('aria-label', '复制代码块');
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(code.textContent);
        toast('已复制');
      } catch (_) {
        toast('无法复制到剪贴板');
      }
    };
    pre.replaceWith(block);
    block.append(pre, copy);
  }
}

// Live text: chat drafts are replaced in place; work openings remain and the final report is appended after them.
// Leswi never sends a hidden block here.
const writing = {};
// Keep live replies across tab changes. Only work openings survive the final reply.
const replyDrafts = new Map(), workOpenings = new Map();
const replyLane = d => 'lane' in d ? d.lane || '' : lane;
const replyDraftKey = d => d.execution || `${replyLane(d)}\n${d.member}`;
function workOpeningEl(reply, text) {
  const el = messageEl({member: reply.member, text});
  el.dataset.openingFor = reply.id;
  return el;
}
function showPartial(d) {
  const key = d.execution || d.member;
  if (!String(d.text || '').trim()) {
    if (d.opening) dropPartial(key);  // A final-only stream may retract its entire work draft.
    return;  // Silence before the first tool must not leave an empty bubble.
  }
  let el = writing[key];
  if (!el) {
    el = document.createElement('div'); el.className = 'msg ai writing';
    el.innerHTML = `<div class="who">${avatar(d.member, 26)}<span class="nm">${esc(label(d.member))}</span></div><div class="md"></div>`;
    el.dataset.writingMember = d.member;
    writing[key] = el; add(el);
  }
  const stick = nearBottom();
  el.querySelector('.md').innerHTML = md(d.text);
  wireCodeCopies(el);
  if (stick) toBottom();
}
function dropPartial(member) { if (writing[member]) { writing[member].remove(); delete writing[member]; } }

// ----- gallery pictures --------------------------------------------------------------------------
function figureHtml(g) {
  const badges = [`<span>第 ${g.version} 版</span>`];
  if (g.final) badges.push('<b class="final">✓ 定稿</b>');
  if (g.favorite) badges.push('<b class="fav">★ 收藏</b>');
  if (!g.full) badges.push('<span>原图已清理，只留缩略图</span>');
  else if (g.days_left !== null && g.days_left <= 7) badges.push(`<b class="soon">${g.days_left} 天后只留缩略图</b>`);
  return `<img src="${esc(g.url)}" alt="${esc(g.subject)}" data-full="${esc(g.url)}"${g.full ? '' : ' class="thumb-only"'}>`
    + `<div class="badges">${badges.join(' · ')}</div><figcaption>`
    + (g.final ? '' : `<button data-g="final" title="就要这张：保存进绑定的项目，并记下这次的要求和画法">定稿</button>`)
    + `<button data-g="favorite" data-on="${g.favorite ? '0' : '1'}">${g.favorite ? '取消收藏' : '收藏'}</button>`
    + `<button data-g="reuse" title="把这张图加到下一条消息里，接着改">用这张继续</button><button data-g="save">另存…</button></figcaption>`;
}
function galleryHtml(list) {
  if (!list.length) return '';
  return '<div class="pics">' + list.map(g => `<figure data-gid="${g.id}" data-task="${g.task}">${figureHtml(g)}</figure>`).join('') + '</div>';
}
function updateFigure(g) {
  document.querySelectorAll(`figure[data-gid="${g.id}"]`).forEach(f => {
    if (fileSpace(f.querySelector('img').src) !== fileSpace(g.url)) return;
    const choice = f.querySelector('[data-draw-sample]');
    f.innerHTML = figureHtml(g);
    if (choice && g.full) f.querySelector('figcaption').before(choice);
    wireGallery(f.parentElement);
  });
}
function wireGallery(el) {
  el.querySelectorAll('figure[data-gid] img').forEach(img => img.onclick = () => Viewer.open(img));
  el.querySelectorAll('figure[data-gid] [data-g]').forEach(b => b.onclick = async () => {
    const fig = b.closest('figure'), id = +fig.dataset.gid, what = b.dataset.g, src = fig.querySelector('img').src;
    const space = fileSpace(src);
    try {
      if (what === 'final') {
        const r = await act('gallery', { do: 'final', id, space });
        document.querySelectorAll(`figure[data-task="${fig.dataset.task}"]`).forEach(f => {
          if (fileSpace(f.querySelector('img').src) !== space) return;
          const badge = f.querySelector('.final'); if (badge && +f.dataset.gid !== id) { badge.remove(); }
          if (+f.dataset.gid !== id && !f.querySelector('[data-g="final"]')) {
            const btn = document.createElement('button'); btn.dataset.g = 'final'; btn.textContent = '改定这张';
            f.querySelector('figcaption').prepend(btn); wireGallery(f.parentElement);
          }
        });
        updateFigure(r.item);
        toast('已定稿' + (r.saved_to ? '，原图已存进项目：' + r.saved_to : '。没有绑定项目，需要的话点“另存…”。'));
      } else if (what === 'favorite') {
        const r = await act('gallery', { do: 'favorite', id, on: b.dataset.on === '1', space });
        updateFigure(r.item);
      } else if (what === 'reuse') {
        const p = await act('gallery', { do: 'reuse', id, space });
        p.preview = src; addAttachment(p, space);
        if (space === S.space.id) $('input').focus();
      } else if (what === 'save') {
        const r = await act('gallery', { do: 'save', id, space }); if (r.ok) toast('已保存到 ' + r.path);
      }
    } catch (e) { toast(e.message); }
  });
}
async function loadGalleryView() {
  const turn = histSpaceTurn, seq = histSeq;
  const r = await act('gallery', { do: 'list', space: S.space.id });
  if (turn !== histSpaceTurn || seq !== histSeq) return;
  const list = $('histList'); list.innerHTML = `<div class="older">画廊 ${(r.usage / 1048576).toFixed(1)} MB / 上限 ${r.cap} MB · ${r.items.length} 张</div>`;
  const groups = {};
  for (const g of r.items) (groups[g.task] = groups[g.task] || []).push(g);
  for (const items of Object.values(groups)) {
    const box = document.createElement('div'); box.className = 'gallery-group';
    box.innerHTML = `<div class="gallery-title">${esc(items[0].subject)}</div>` + galleryHtml(items.sort((a, b) => a.version - b.version));
    list.appendChild(box); wireGallery(box);
  }
  if (!r.items.length) list.innerHTML += '<div class="older">还没有画过图。</div>';
  $('histMore').hidden = true;
}
function pictures(list, caption = '') {
  if (!list.length) return '';
  const grouped = list.length > 1;
  const cls = grouped ? ' pics-group' + (list.length === 2 ? ' pics-pair' : '') : '';
  return `<div class="pics${cls}">` + list.map(f => '<figure>'
    + (grouped ? '<button type="button" class="picture-tile" title="放大图片">' : '')
    + `<img src="${esc(f.url)}" alt="${esc(f.name)}" data-full="${esc(f.url)}">`
    + (grouped ? '</button>' : '') + '<figcaption>' + (S && S.life ? '' :
      `<button data-reuse="${f.original}:${f.index}" title="把这张图加到下一条消息里，接着改或让大家看">用这张继续</button>`)
    + (f.life_photo ? `<button data-photo-like="${f.original}" aria-pressed="${!!f.liked}" ${f.liked ? 'disabled' : ''}>${f.liked ? '已点赞' : '这张好'}</button>` : '')
    + `<button data-save="${f.original}:${f.index}">${S && S.life && !f.life_photo ? '存下这个表情…' : '另存…'}</button></figcaption>`
    + (caption ? `<div class="reply-picture-caption">${caption}</div>` : '') + '</figure>').join('') + '</div>';
}
function wirePictures(el) {
  el.querySelectorAll('.pics img').forEach(img => {
    (img.closest('.picture-tile') || img).onclick = () => Viewer.open(img);
  });
  el.querySelectorAll('[data-photo-like]').forEach(b => b.onclick = async () => {
    b.disabled = true;
    const space = fileSpace(b.closest('figure').querySelector('img').src);
    try {
      await act('like_life_photo', { original: Number(b.dataset.photoLike), space });
      b.textContent = '已点赞';
      b.setAttribute('aria-pressed', 'true');
    } catch (err) {
      b.disabled = false;
      toast(err.message);
    }
  });
  el.querySelectorAll('[data-reuse]').forEach(b => b.onclick = async () => {
    const [original, index] = b.dataset.reuse.split(':').map(Number);
    const src = b.closest('figure').querySelector('img').src, space = fileSpace(src);
    try {
      const p = await act('reuse', { original, index, space });
      p.preview = src; addAttachment(p, space);
      if (space === S.space.id) $('input').focus();
    }
    catch (e) { toast(e.message); }
  });
  el.querySelectorAll('[data-save]').forEach(b => b.onclick = async () => {
    const [original, index] = b.dataset.save.split(':').map(Number);
    const space = fileSpace(b.closest('figure').querySelector('img').src);
    try { const r = await act('save_file', { original, index, space }); if (r.ok) toast('已保存到 ' + r.path); } catch (e) { toast('没有保存：' + e.message); }
  });
}
// The picture viewer (user 2026-11-17): the chat keeps small pictures; one opens here, pages through the others shown
// beside it (the chat, or the history drawer), and zooms with the wheel, the buttons or a click; dragging pans.
const Viewer = (() => {
  let list = [], at = 0, scale = 1, x = 0, y = 0, drag = null, wired = false;
  const MIN = 1, MAX = 8;
  function build() {
    const v = $('viewer');
    if (wired || !v) return; wired = true;
    v.insertAdjacentHTML('beforeend', '<div class="viewer-bar" data-viewer-bar>'
      + '<button data-v="prev" title="上一张（←）">‹</button><span data-v="count"></span><button data-v="next" title="下一张（→）">›</button>'
      + '<i></i><button data-v="out" title="缩小（-）">−</button><span data-v="zoom"></span><button data-v="in" title="放大（+）">+</button>'
      + '<button data-v="fit" title="恢复原样（0）">适应</button><i></i><button data-v="close" title="关闭（Esc）">×</button></div>'
      + '<button class="viewer-close" title="关闭图片（Esc）" aria-label="关闭图片">×</button>');
    const img = $('viewerImg');
    v.querySelector('.viewer-close').onclick = close;
    v.onclick = e => { if (e.target === v) close(); };
    v.querySelector('[data-viewer-bar]').onclick = e => {
      const b = e.target.closest('[data-v]'); if (!b) return;
      ({prev: () => go(-1), next: () => go(1), out: () => zoom(scale / 1.5), in: () => zoom(scale * 1.5), fit: () => zoom(1), close})[b.dataset.v]?.();
    };
    img.onclick = e => { if (drag && drag.moved) return; zoom(scale > 1 ? 1 : 2, e.clientX, e.clientY); };
    v.addEventListener('wheel', e => { if (v.hidden) return; e.preventDefault(); zoom(scale * (e.deltaY < 0 ? 1.2 : 1 / 1.2), e.clientX, e.clientY); }, {passive: false});
    img.addEventListener('pointerdown', e => {
      if (scale <= 1) return;
      e.preventDefault(); drag = {sx: e.clientX, sy: e.clientY, x, y, moved: false}; img.setPointerCapture(e.pointerId);
    });
    img.addEventListener('pointermove', e => {
      if (!drag || drag.sx == null) return;
      const dx = e.clientX - drag.sx, dy = e.clientY - drag.sy;
      if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
      x = drag.x + dx; y = drag.y + dy; paint();
    });
    img.addEventListener('pointerup', () => { if (drag) { drag.sx = null; setTimeout(() => { drag = null; }); } });
    addEventListener('keydown', e => {
      if (v.hidden || e.ctrlKey || e.metaKey || e.altKey) return;
      const keys = {Escape: close, ArrowLeft: () => go(-1), ArrowRight: () => go(1), '+': () => zoom(scale * 1.5), '=': () => zoom(scale * 1.5), '-': () => zoom(scale / 1.5), '0': () => zoom(1)};
      if (keys[e.key]) { e.preventDefault(); keys[e.key](); }
    });
  }
  function paint() {
    const img = $('viewerImg'), v = $('viewer');
    img.style.transform = scale === 1 ? '' : `translate(${x}px, ${y}px) scale(${scale})`;
    img.classList.toggle('zoomed', scale > 1);
    const count = v.querySelector('[data-v="count"]'), z = v.querySelector('[data-v="zoom"]');
    if (count) count.textContent = `${at + 1} / ${list.length}`;
    if (z) z.textContent = Math.round(scale * 100) + '%';
    v.querySelectorAll('[data-v="prev"],[data-v="next"],[data-v="count"]').forEach(b => { b.hidden = list.length < 2; });
    const prev = v.querySelector('[data-v="prev"]'), next = v.querySelector('[data-v="next"]');
    if (prev) prev.disabled = at === 0;
    if (next) next.disabled = at === list.length - 1;
  }
  // Zoom keeping the point under the mouse in place (the middle of the window when there is no mouse point).
  function zoom(to, px, py) {
    const next = Math.min(MAX, Math.max(MIN, to)), r = $('viewer').getBoundingClientRect();
    if (next === 1) { x = y = 0; }
    else {
      const cx = (px ?? r.left + r.width / 2) - (r.left + r.width / 2), cy = (py ?? r.top + r.height / 2) - (r.top + r.height / 2);
      x = cx - (next / scale) * (cx - x); y = cy - (next / scale) * (cy - y);
    }
    scale = next; paint();
  }
  function show(i) {
    at = Math.max(0, Math.min(list.length - 1, i));
    const src = list[at], img = $('viewerImg');
    img.classList.toggle('vector', /\.svg$/i.test(src.alt));  // an SVG with only a viewBox has no size of its own
    img.src = src.dataset.full || src.src; img.alt = src.alt;
    scale = 1; x = y = 0; paint();
  }
  function go(step) { if (list.length) show(at + step); }
  function open(img) {
    build();
    const scope = img.closest('#chips, .interjection-files, #notepad, #histList, #thread, .progress-updates, #progressBody') || document;
    list = [...scope.querySelectorAll(img.closest('.attachment-preview') ? '.attachment-preview img' : '.pics img')];
    if (!list.includes(img)) list = [img];
    $('viewer').hidden = false; show(list.indexOf(img));
  }
  function close() { $('viewer').hidden = true; $('viewerImg').src = ''; list = []; scale = 1; x = y = 0; paint(); }
  return {open, close};
})();
function splitFiles(text) {
  const m = String(text).match(/^([\s\S]*?)\n?（附件：(.+)）$/);
  return m ? [m[1], '附件：' + m[2]] : [text, ''];
}
function add(el, replyId) {
  const t = $('thread');
  const reply = replyId && t.querySelector(`.msg.ai[data-message-id="${Number(replyId)}"]`);
  if (!reply && ProgressUI.route(el)) return;
  const stick = nearBottom();
  (reply || t).appendChild(el);
  while (t.children.length > MAX_SHOWN) {
    const waiting = t.firstChild.querySelector('[data-build] button:not(:disabled)');
    if (waiting) ProgressUI.route(waiting.closest('[data-build]'));
    t.firstChild.remove();
  }
  if (t.children.length >= MAX_SHOWN && !t.querySelector('.older')) {
    const o = document.createElement('div'); o.className = 'older'; o.textContent = '更早的消息可以点右上角“历史”查看';
    t.insertBefore(o, t.firstChild);
  }
  if (stick) toBottom();
}
function note(text, kind = '', after) {
  const el = document.createElement('div');
  el.className = 'msg note ' + kind; el.textContent = text; add(el, after);
}
function requestFeedback(after, text, id = after) {
  const thread = $('thread'), key = CSS.escape(String(id));
  const stick = nearBottom(), parent = String(after);
  let anchor = thread.querySelector(`[data-message-id="${CSS.escape(parent)}"]`);
  const el = thread.querySelector(`[data-request-feedback="${key}"]`) || document.createElement('div');
  el.className = 'msg note'; el.textContent = text;
  el.dataset.requestFeedback = id;
  if (anchor && !el.dataset.requestAnchor) {
    while (anchor.nextElementSibling?.dataset.requestAnchor === parent) anchor = anchor.nextElementSibling;
    el.dataset.requestAnchor = parent;
    anchor.after(el);
  } else if (!el.isConnected) thread.appendChild(el);
  if (stick) toBottom();
}
// Developer-mode lines: the window's words, names and her request words each their own piece (see piecesHtml).
function devNote(list, kind = 'dev') {
  const el = document.createElement('div');
  el.className = 'msg note ' + kind; el.innerHTML = piecesHtml(list); add(el);
}
const joined = (list, sep) => list.flatMap((x, i) => i ? [sep, ...[].concat(x)] : [].concat(x));
// layers.trace_summary, all the software's own words: "工作：第 3 章、原话 #5 · 家园（换边带一句）：无章节或旧原话"
const tracePieces = s => joined(String(s || '').split(' · ').map(one => {
  const at = one.indexOf('：');
  return at < 0 ? [one] : [one.slice(0, at + 1), ...joined(one.slice(at + 1).split('、'), '、')];
}), ' · ');
// fetch.describe_parts: chapter numbers are ours, search words and skill names are hers
const fetchPieces = d => !d.parts ? [{theirs: d.request}]
  : joined(d.parts.map(p => [p.say, ...joined(p.names.map(n => p.ours ? n : {theirs: n}), p.sep || '、')]), '；');
function showsMemoryTrace(d) {
  return S.dev && d.space === S.space.id && (d.lane == null || d.lane === lane);
}
// A line carrying a member's own words: her Markdown is shown as formatting, not as raw ** (2026-11-11).
function mdNote(text) {
  const el = document.createElement('div');
  el.className = 'msg note md'; el.innerHTML = md(text); add(el);
}
// The companion reached out while the user is elsewhere: a small bubble in the corner, never inside the work chat.
// While a space change is under way the page may still show the old chat: a reminder then waits for the new state,
// which decides by the room really open and the unread still counted (Codex review 2026-12-08).
// bubbleSeq: the order reminders reached the page. Two may come between the same state reads, so the read count
// cannot tell which is newer (Codex review 2026-12-08, seventh version).
const heldBubbles = new Map();
let bubbleSeq = 0;
function lifeBubble(d) {
  if (spacePending || spaceSynced !== spaceTurn) { heldBubbles.set(d.life, {...d, read: stateReads, seq: ++bubbleSeq}); return; }
  // A held reminder keeps the order it came in: it neither replaces a newer bubble nor its count.
  const came = d.held ?? ++bubbleSeq;
  if (d.held == null) {
    heldBubbles.delete(d.life);  // this newer count replaces a held one still waiting for a read
    countedAt.set(d.life, stateReads);
  }
  if (S?.space?.id === d.life) return;  // counted just before the user opened her chat: it is on screen already
  const shown = [...document.querySelectorAll('.life-bubble')];
  if (d.held != null && shown.some(e => +e.dataset.came > came)) return;  // the side still has its red dot
  shown.forEach(e => e.remove());
  if (hiddenLife(d.life)) {  // the companion area is hidden: keep count quietly, shown once it is back
    if (!S) return;
    S.life_unread = d.unread_all;
    const chat = S.spaces.find(s => s.id === d.life);
    if (chat) chat.unread = d.unread;
    return;
  }
  const el = document.createElement('div');
  el.className = 'life-bubble';
  el.dataset.life = d.life;
  el.dataset.came = came;
  el.innerHTML = `${avatar(d.member, 36)}<div><b data-i18n-skip>${esc(d.label)}</b><div><span data-i18n-skip>${esc(d.text.slice(0, 80))}</span>${d.sticker ? ' [表情]' : ''}</div></div>
    <button type="button" class="life-bubble-close" aria-label="关闭提醒" title="关闭提醒">×</button>`;
  el.title = '点一下去看看';
  el.onclick = () => { el.remove(); switchSpace(d.life); };
  el.querySelector('.life-bubble-close').onclick = e => { e.stopPropagation(); el.remove(); };
  document.body.appendChild(el);
  setTimeout(() => el.classList.add('fade'), 30000);  // long enough to notice while busy; the red dot stays anyway
  setTimeout(() => el.remove(), 31000);
  if (S) {
    S.life_unread = d.unread_all;
    const chat = S.spaces.find(s => s.id === d.life);
    if (chat) chat.unread = d.unread;
    renderSide();
  }
}
// A member asks to use a skill that costs the user's quota (drawing): nothing happens until the user answers.
let skillRequestRevision = 0;
const drawSampleControls = '[data-draw-sample], [data-draw-discard]';
function drawSampleButtons(host, request, space) {
  const setDisabled = disabled => host.querySelectorAll(drawSampleControls).forEach(b => b.disabled = disabled);
  const answer = async (button, choice) => {
    if (button.disabled) return;
    setDisabled(true);
    try { await actionsIn(space)('draw_sample_answer', {id: request.id, ...choice}); }
    catch (e) { setDisabled(false); toast(e.message); }
  };
  let discard = host.querySelector('[data-draw-discard]');
  if (!discard) {
    discard = document.createElement('button');
    discard.type = 'button';
    discard.className = 'ghost';
    discard.dataset.drawDiscard = '';
    discard.textContent = '这组不用了';
    discard.onclick = () => answer(discard, {cancel: true});
    host.querySelector('.pics')?.after(discard);
    if (!discard.parentNode) host.appendChild(discard);
  }
  for (const figure of host.querySelectorAll('figure[data-gid]')) {
    const id = +figure.dataset.gid;
    if (!request.results.includes(id) || !figure.querySelector('img:not(.thumb-only)') || figure.querySelector('[data-draw-sample]')) continue;
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = '选这张样图';
    button.dataset.drawSample = id;
    button.disabled = discard.disabled;
    button.onclick = () => answer(button, {picture: id});
    figure.querySelector('figcaption').before(button);
  }
}
function skillCard(d) {
  if (d.background && (d.lane || '') !== lane) return;
  const selector = `[data-skill-request="${CSS.escape(d.id)}"]`;
  const prior = document.querySelector(selector);
  if (prior && !d.status) return;
  const space = S.space.id, act = actionsIn(space);
  const result = d.reply && $('thread').querySelector(`[data-message-id="${Number(d.reply)}"]`);
  if (d.status === 'choose' && result?.querySelector('figure[data-gid]')) {
    drawSampleButtons(result, d, space);
    prior?.remove();
    return;
  }
  if (d.status === 'done' || d.status === 'discarded')
    result?.querySelectorAll(drawSampleControls).forEach(button => button.remove());
  const el = document.createElement('div');
  el.className = 'msg note skill-ask';
  el.dataset.skillRequest = d.id;
  if (d.background) el.dataset.backgroundDraw = '1';
  if (d.status) {
    const words = {queued: '后台生图排队中', drawing: '后台生图中…', choose: '样图已生成，请选一张', done: '已交回原任务',
                   failed: '后台生图失败', cancelled: '后台生图已停止', discarded: '已取消选图，原图留在画廊。'};
    el.innerHTML = `${avatar(d.member, 22)} <b data-i18n-skip>${esc(d.label)}</b> · ${esc(words[d.status])}
      ${d.status === 'failed' && d.reason ? `<div class="hint">${esc(d.reason)}</div>` : ''}`;
    const finished = d.status === 'done' || d.status === 'discarded';
    if (prior) prior.replaceWith(el); else add(el, d.choose && finished ? d.reply : undefined);
    if (d.status === 'choose') {
      drawSampleButtons(el, d, space);
      // Older pending drawings can be outside the visible chat page. Fetch just their original reply.
      const query = new URLSearchParams({limit: 1, before: Number(d.reply) + 1, lane: JSON.stringify(lane)});
      api(spacePath('/api/messages?' + query, space)).then(([reply]) => {
        if (!el.isConnected || S.space.id !== space || (d.lane || '') !== lane || reply?.id !== d.reply) return;
        el.querySelector('[data-draw-discard]').insertAdjacentHTML('beforebegin',
          galleryHtml((reply.gallery || []).filter(g => d.results.includes(g.id))));
        wireGallery(el);
        drawSampleButtons(el, d, space);
      }).catch(e => { if (el.isConnected) toast(e.message); });
    }
    return;
  }
  el.innerHTML = `${avatar(d.member, 22)} <b data-i18n-skip>${esc(d.label)}</b> 想用「${esc(d.skill)}」${d.count > 1 ? `画 ${d.count} 张` : ''}：
    <div class="skill-req" data-i18n-skip>${esc(d.request)}</div>
    ${(d.references || []).length ? `<div class="hint">会带上参考图：${esc(d.references.join('、'))}</div>` : ''}
    ${(d.pictures || []).length ? `<div class="hint">会带上你前面贴的参考图：${esc(d.pictures.join('、'))}</div>` : ''}
    <div class="row">${(d.drawers || []).length > 1 ? `<select data-drawer>${d.drawers.map(x => `<option value="${esc(x.id)}">让 ${esc(x.label)} 画</option>`).join('')}</select>` : ''}
      <button class="primary" data-yes>${!d.background && (d.drawers || []).length === 1 ? `让 ${esc(d.drawers[0].label)} 画` : '画吧'}</button><button class="ghost" data-no>不用</button></div>`;
  const answer = async accept => {
    el.querySelectorAll('button,select').forEach(b => b.disabled = true);
    const pick = el.querySelector('[data-drawer]');
    try {
      await act('skill_answer', { id: d.id, accept, drawer: pick ? pick.value : undefined });
      if (space === S.space.id) {
        if (accept && d.background) return;
        S.skill_requests = (S.skill_requests || []).filter(card => card.id !== d.id);
        skillRequestRevision++;
        const row = document.querySelector(selector)?.querySelector('.row');
        if (row) row.textContent = accept ? '你同意了，正在画…' : '你没有同意。';
      }
    }
    catch (e) { el.querySelector('.row').textContent = e.message; }
  };
  el.querySelector('[data-yes]').onclick = () => answer(true);
  el.querySelector('[data-no]').onclick = () => answer(false);
  add(el);
}
let importCardRevision = 0;
let addonCardRevision = 0;
function finishChatImportCard(space, d) {
  if (S?.space.id !== space) return;
  S.chat_import_cards = (S.chat_import_cards || []).filter(card => card.id !== d.id);
  importCardRevision++;
  const el = document.querySelector(`[data-chat-import-card="${CSS.escape(d.id)}"]`);
  if (!el) return;
  el.dataset.importFinished = '';
  el.querySelector('[data-import-fields]').replaceChildren();
  el.querySelector('[data-import-result]').innerHTML = d.cancelled ? '已取消导入。'
    : `<span>已导入 ${esc(d.count)} 段。</span>${d.existing ? ` <span>已有 ${esc(d.existing)} 段。</span>` : ''}${d.running ? ' <span>正在后台整理。</span>' : ''}`;
}
function renderLifeImportCards() {
  const host = $('lifeImportCards');
  if (!host || host.dataset.space !== S.space.id) return;
  const cards = S.chat_import_cards || [];
  for (const card of [...host.children]) {
    if (!card.hasAttribute('data-import-finished') && !cards.some(d => d.id === card.dataset.chatImportCard)) card.remove();
  }
  for (const card of cards) chatImportCard(card, host);
}
function chatImportCard(d, host = $('thread')) {
  const space = S.space.id, call = actionsIn(space);
  if (d.replaces) host.querySelector(`[data-chat-import-card="${CSS.escape(d.replaces)}"]`)?.remove();
  if (elsewhere(d) || host.querySelector(`[data-chat-import-card="${CSS.escape(d.id)}"]`)) return;
  const el = document.createElement('article');
  el.className = 'msg import-card review-item';
  el.dataset.chatImportCard = d.id;
  let estimate = '';
  const options = (pairs, selected = '') => pairs.map(([value, name]) =>
    `<option data-i18n-skip value="${esc(value)}"${value === selected ? ' selected' : ''}>${esc(name)}</option>`).join('');
  const members = Object.entries(d.members), memberOptions = options(members);
  const rows = d.conversations.map(item => {
    const speakers = (item.roles || []).map(row => [row.name, row.name]);
    const only = role => item.roles?.filter(row => row.role === role).length === 1
      ? item.roles.find(row => row.role === role).name : '';
    return `<div class="review-item" data-import-session="${esc(item.id)}">
      <label data-i18n-skip><input type="checkbox" data-import-pick checked> ${esc(item.title)}</label>
      <div class="muted" data-i18n-skip>${esc([item.source, item.file, item.time_span?.join(' ～ ')].filter(Boolean).join(' · '))}</div>
      ${d.life && item.missing_time ? `<p class="muted">${missingImportTime}</p>` : ''}
      <div class="muted"><span>${item.messages} 条原话</span>
        ${item.media ? ` · <span>${item.media} 个媒体，缺少 ${item.missing_media} 个原件</span>` : ''}</div>
      <details data-import-sample><summary>查看原话样本</summary><div></div></details>
      <div class="row">${d.life
        ? `<label>哪位发言人对应陪伴 <select data-import-speaker><option value="">请选择</option>${options(speakers, only('assistant'))}</select></label>
          <label>哪位是你 <select data-import-user><option value="">未指定</option>${options(speakers, only('user'))}</select></label>`
        : item.owner ? `<span>归属</span> ${asWritten(d.members[item.owner])}`
          : `<label>归属 <select data-import-owner><option value="">请选择</option>${memberOptions}</select></label>`}</div>
    </div>`;
  });
  el.innerHTML = `<b>导入聊天记录</b><p data-import-result role="status"></p>
    <div data-import-fields>
      ${d.life ? `<label>归属 <select data-import-member>${members.length === 1 ? '' : '<option value="">请选择陪伴成员</option>'}${memberOptions}</select></label>`
        : '<p class="muted">选中的原话会保存到当前工作空间，空间内成员可以搜索。</p>'}
      ${rows.join('')}
      <p data-import-estimate hidden aria-live="polite"></p>
      <div class="row">
        <button class="ghost" data-import-cancel>取消</button>
        ${d.life ? '<button class="ghost" data-import-calculate>查看预计用量</button>' : ''}
        <button class="primary" data-import-confirm>${d.life ? '确认只导入原话' : '确认导入'}</button>
        ${d.life ? '<button class="primary" data-import-organize hidden>确认导入并整理</button>' : ''}
      </div>
    </div>`;
  for (const details of el.querySelectorAll('[data-import-sample]')) details.ontoggle = async () => {
    if (!details.open || details.dataset.loaded) return;
    const target = details.lastElementChild;
    details.dataset.loaded = 'pending';
    target.textContent = '正在读取…';
    try {
      const got = await call('chat_import_card_sample', {id: d.id, session_id: details.closest('[data-import-session]').dataset.importSession});
      target.innerHTML = got.sample.map(row => `<p data-i18n-skip><b>${esc(row.speaker)}</b>
        ${esc(row.timestamp || '')}<br>${esc(row.text)} ${esc(row.media.join('、'))}</p>`).join('');
      details.dataset.loaded = 'true';
    } catch (e) { target.textContent = e.message; delete details.dataset.loaded; }
  };
  const estimateLine = el.querySelector('[data-import-estimate]');
  const organizeButton = el.querySelector('[data-import-organize]');
  el.onchange = () => {
    estimate = '';
    estimateLine.hidden = true;
    if (organizeButton) organizeButton.hidden = true;
  };
  const submit = async action => {
    if (space !== S.space.id || (d.lane || '') !== lane) return;
    const body = {id: d.id, conversations: [], owners: {}, roles: {}};
    if (action !== 'cancel') {
      for (const row of el.querySelectorAll('[data-import-session]')) {
        if (!row.querySelector('[data-import-pick]').checked) continue;
        const key = row.dataset.importSession;
        body.conversations.push(key);
        if (d.life) body.roles[key] = {speaker: row.querySelector('[data-import-speaker]').value, user: row.querySelector('[data-import-user]').value};
        else if (row.querySelector('[data-import-owner]')) body.owners[key] = row.querySelector('[data-import-owner]').value;
      }
      if (d.life) body.member = el.querySelector('[data-import-member]').value;
      if (!body.conversations.length) return toast('请选择要导入的聊天。');
    }
    body.organize = action === 'organize';
    body.estimate = estimate;
    const controls = [...el.querySelectorAll('button,input,select')];
    controls.forEach(node => node.disabled = true);
    try {
      const result = await call('chat_import_card_' + (action === 'organize' ? 'confirm' : action), body);
      if (action !== 'estimate') finishChatImportCard(space, {id: d.id, ...result});
      else {
        estimate = result.id;
        estimateLine.innerHTML = importUsageHtml(result);
        estimateLine.hidden = false;
        organizeButton.hidden = !result.requests;
      }
    } catch (e) { toast(e.message); }
    finally { controls.forEach(node => node.disabled = false); }
  };
  el.querySelector('[data-import-cancel]').onclick = () => submit('cancel');
  el.querySelector('[data-import-confirm]').onclick = () => submit('confirm');
  if (d.life) {
    el.querySelector('[data-import-calculate]').onclick = () => submit('estimate');
    organizeButton.onclick = () => submit('organize');
  }
  if (host === $('thread')) add(el);
  else host.appendChild(el);
}
let buildRequestRevision = 0;
function finishBuildRequest(space, id, message) {
  if (S.space.id !== space) return;
  S.build_requests = (S.build_requests || []).filter(card => card.id !== id);
  buildRequestRevision++;
  document.querySelectorAll(`[data-build="${CSS.escape(id)}"] .row`).forEach(row => row.textContent = message);
}
// A member judged the user wants changes; maximum permissions are off, so the user is asked at the action (one click).
function buildCard(d) {
  if (elsewhere(d) || document.querySelector(`[data-build="${CSS.escape(d.id)}"]`)) return;
  if (d.team_choice) return teamChoiceCard(d);
  const space = S.space.id, act = actionsIn(space);
  const el = document.createElement('div');
  const steps = d.relay_items;
  el.className = steps ? 'msg note skill-ask team-card team-plan' : 'msg note skill-ask';
  el.dataset.build = d.id;
  const resume = d.resume;
  const content = steps ? `<header class="team-card-heading"><b>${resume ? (resume.added.length ? '确认新增文件范围' : `恢复第 ${resume.step} 步`) : '团队分工'}</b>
    ${d.team_plan && d.project ? `<span class="team-meta"><span>项目</span> ${asWritten(projectName(d.project))}</span>` : ''}</header>
    <ol class="team-steps">${steps.map(s => `<li>
      <b>${asWritten(s['编号'] || s['成员'])}</b>
      <p>${asWritten(s['做什么'])}</p>
      <div class="team-step-meta">
        <span><span>负责人</span> <strong>${asWritten(label(s['成员']))}</strong></span>
        <span><span>验收人</span> <strong>${asWritten(label(s['验收人']))}</strong></span>
        <span>${s['只读'] ? '<span>只读任务</span>' : `<span>文件范围</span> ${s['文件']?.length ? asWritten(s['文件'].join('、')) : '<span>整个项目</span>'}`}</span>
        ${resume && s['新建']?.length ? `<span><span>新建</span> ${asWritten(s['新建'].join('、'))}</span>` : ''}
        <span>${s['等谁']?.length ? `<span>等这些步骤验收通过</span> <strong>${asWritten(s['等谁'].join('、'))}</strong>` : '<span>无前置步骤</span>'}</span>
      </div>
    </li>`).join('')}</ol>
    ${resume?.added.length ? `<p class="team-note"><span>本次新增文件</span> ${asWritten(resume.added.join('、'))}</p>` : ''}
    ${resume?.unverified.length ? `<p class="team-note"><span>请确认这些前置步骤已完成</span> ${asWritten(resume.unverified.join('、'))}</p>` : ''}
    ${resume ? '' : '<p class="team-note">无前置步骤的任务，成员和文件互不冲突时可以同时做。</p>'}`
    : `${avatar(d.member, 22)} <b data-i18n-skip>${esc(d.label)}</b> 要动手：<div class="skill-req">${asWritten(d.what)}<span>（等你同意）</span></div>`;
  el.innerHTML = content + (steps
    ? `<div class="row"><button class="ghost" data-no>取消</button><button class="primary" data-yes>${resume ? (resume.added.length ? '同意新增范围' : '确认恢复') : '确认开工'}</button></div>`
    : '<div class="row"><button class="primary" data-yes>同意</button><button class="ghost" data-no>不用</button></div>');
  const answer = async accept => {
    el.querySelectorAll('button').forEach(b => b.disabled = true);
    try {
      await act('build_answer', { id: d.id, accept });
      finishBuildRequest(space, d.id, steps ? (accept ? '已确认团队分工。' : '已取消团队分工。')
        : (accept ? '你同意了，她接着动手。' : '你没有同意，她不会改。'));
    }
    catch (e) { toast(e.message); el.querySelectorAll('button').forEach(b => b.disabled = false); }
  };
  el.querySelector('[data-yes]').onclick = () => answer(true);
  el.querySelector('[data-no]').onclick = () => answer(false);
  add(el, d.team_plan && d.reply_id);
}
function teamChoiceCard(d) {
  const space = S.space.id, act = actionsIn(space), choice = d.team_choice;
  const el = document.createElement('div');
  el.className = 'msg note skill-ask team-card team-choice'; el.dataset.build = d.id;
  el.innerHTML = `<header class="team-card-heading"><b>${choice.kind === 'repair' ? '分工需要修正' : '团队任务 · 等你选择'}</b></header>
    <p class="team-question">${asWritten(choice.question)}</p>
    <div class="row"><div class="team-options">${choice.options.map((opt, index) =>
      `<button data-team-option="${index}"><strong>${asWritten(opt.label)}</strong>
      ${opt.detail ? `<span class="team-option-detail">${asWritten(opt.detail)}</span>` : ''}</button>`).join('')}</div>
    <div class="team-choice-actions">
      ${choice.kind ? '' : '<div class="team-custom"><input data-team-custom aria-label="自己补充" placeholder="自己补充"><button class="ghost" data-team-send>提交补充</button></div>'}
      <button class="ghost" data-team-cancel>取消</button>
    </div></div>`;
  const send = async (action, payload, done) => {
    const controls = el.querySelectorAll('button,input');
    controls.forEach(c => c.disabled = true);
    try {
      await act(action, {id: d.id, ...payload});
      finishBuildRequest(space, d.id, done);
    } catch (e) {
      toast(e.message); controls.forEach(c => c.disabled = false);
    }
  };
  el.querySelectorAll('[data-team-option]').forEach(b => b.onclick = () =>
    send('team_answer', {index: Number(b.dataset.teamOption)}, '已交给规划成员。'));
  const custom = el.querySelector('[data-team-custom]');
  if (custom) el.querySelector('[data-team-send]').onclick = () => {
    if (custom.value.trim()) return send('team_answer', {custom: custom.value.trim()}, '已交给规划成员。');
    custom.focus();
  };
  el.querySelector('[data-team-cancel]').onclick = () => send('build_answer', {accept: false}, '已取消。');
  add(el, d.reply_id);
}
function toast(text) {
  const t = $('toast'); t.textContent = text; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => t.hidden = true, 3200);
}

// A line of the window's words around what people wrote: a string is the window's (its own piece, so it switches
// language by itself), {theirs} is a name, a task or a path, kept as written.
const piecesHtml = list => [].concat(list).map(p => typeof p !== 'string' ? `<span data-i18n-skip>${esc(p.theirs)}</span>`
  : p.trim() ? `<span>${esc(p)}</span>` : esc(p)).join('');
function setTyping(member, text, full = '') {
  if (S && !S.life) return;
  if (!text || !text.length) { if (typing[member]) { typing[member].remove(); delete typing[member]; } return; }
  let row = typing[member];
  if (!row) {
    row = document.createElement('div'); row.className = 'typing'; typing[member] = row; $('working').appendChild(row);
  }
  row.innerHTML = `${avatar(member, 20)}<span${full ? ` title="${esc(full)}" data-i18n-skip-title` : ''}><span data-i18n-skip>${esc(label(member))}</span> ${piecesHtml(text)}</span>`
    + `<span class="pulse"><i></i><i></i><i></i></span><button title="只停止它">停止</button>`;
  row.querySelector('button').onclick = () => act('stop', { member });
  if (nearBottom()) toBottom();
}
function showBuildProgress(member) {
  const p = buildProgress[member];
  if (!p) return;
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - p.started));
  const quiet = Math.max(0, Math.floor(Date.now() / 1000 - p.updated));
  const elapsed = seconds >= 60 ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒` : `${seconds} 秒`;
  const m = S && S.members.find(x => x.id === member), task = m && m.task ? m.task.replace(/\s+/g, ' ') : '';
  // a short line here (user 2026-11-02: "可以放在我的书写框上面显示的"); the whole task on hover
  const text = task ? ['正在改项目：', {theirs: task.length > 24 ? task.slice(0, 24) + '…' : task}] : ['正在改项目'];
  text.push(' ', `· 已用时 ${elapsed}`);
  // The software's own words (connectors.activity, DeepSeek's "读 <path>"): only a path is hers.
  const path = /^(读|写|改) ([\s\S]+)$/.exec(p.activity || '');
  if (p.activity) text.push(' ', '· 最近活动：', ...(path ? [path[1], ' ', {theirs: path[2]}] : [p.activity]));
  if (quiet >= 60) text.push(' ', `· ${Math.floor(quiet / 60)} 分钟没有收到可显示的新活动`);
  setTyping(member, text, task);
}
setInterval(() => { for (const m of Object.keys(buildProgress)) showBuildProgress(m); }, 1000);

const pendingMemberEnables = new Map();  // by space and member, so activity redraws keep the user's choice
// User 2026-12-03 (privacy): the whole companion area can be put out of sight from the right-click menu, heading and
// all, and nothing of it shows meanwhile: no red dot, no corner bubble, no system notice. Her messages still arrive.
// Only a glance is kept out, it is no lock. Opening a companion chat by any other way (a new one made) shows it again.
// Kept in the machine-wide UI settings (attention.json): localStorage is per port, and the port can change on restart.
// localStorage only answers before those settings have been read.
const lifeHidden = () => {
  if (typeof attentionPrefs.life_hidden === 'boolean') return attentionPrefs.life_hidden;
  try { return localStorage.getItem('leswi-life-hidden') === '1'; } catch (_) { return false; }
};
function setLifeHidden(on) {
  if (lifeHidden() === on) return;
  attentionPrefs = {...attentionPrefs, life_hidden: on};
  try { localStorage.setItem('leswi-life-hidden', on ? '1' : '0'); } catch (_) {}
  act('attention_settings', {life_hidden: on}).catch(() => toast('隐藏陪伴区没有存下来，重开软件后可能会显示。'));
}
const hiddenLife = id => lifeHidden() && !!S?.spaces.some(s => s.id === id && s.life);
async function hideLife() {
  if (S.space.life) {  // leave it first, so the open chat is not left on screen
    const work = S.spaces.find(s => !s.life);
    if (work) await switchSpace(work.id);
    if (S.space.life) return toast('现在换不出陪伴区，稍后再试。');
  }
  setLifeHidden(true);
  document.querySelectorAll('.life-bubble').forEach(e => e.remove());
  renderSide();
}
// User 2026-12-03: a creation put aside while its chats are read shows the reading on its side row too.
// the reading goes on behind the closed window: look again while it runs, so the row keeps up
setInterval(() => {
  if (S?.creation?.deferred && S.creation.progress?.state === 'running' && !document.hidden) refresh().catch(() => {});
}, 2000);
// the chats are being read right now: a reading left 'paused' from before does not count (checking runs on its own)
const liveReading = progress => progress?.state === 'running' && progress.reading?.state === 'running' && progress.reading.total
  ? progress.reading : null;
function deferredCreationText(progress) {
  const reading = liveReading(progress);
  if (reading) {  // other work (checking, a short read) keeps the old words
    return reading.done < reading.total ? `正在读聊天 ${reading.done} / ${reading.total} 批` : '读完了，正在起草角色卡…';
  }
  if (progress?.state === 'failed') return '没处理完，点开看看';
  if (progress?.state === 'review' && progress.ready) return '读完了，点开继续';
  return '未完成，点开继续';
}
let spaceCategory = 'work', categorySpace = null;
let draggedWorkSpace = '', workOrderSaving = false;
function sidebarSpaces() {
  const rank = new Map((attentionPrefs.work_space_order || []).map((id, index) => [id, index]));
  const work = S.spaces.filter(s => !s.life).sort((a, b) =>
    (rank.get(a.id) ?? Infinity) - (rank.get(b.id) ?? Infinity));
  const life = S.spaces.filter(s => s.life).sort((a, b) => (b.latest_at || 0) - (a.latest_at || 0));
  return [...work, ...life];
}
async function moveWorkSpace(source, target, after = false) {
  if (workOrderSaving || source === target) return;
  const order = sidebarSpaces().filter(s => !s.life).map(s => s.id);
  if (!order.includes(source) || !order.includes(target)) return;
  const previous = attentionPrefs.work_space_order;
  order.splice(order.indexOf(source), 1);
  order.splice(order.indexOf(target) + Number(after), 0, source);
  attentionPrefs = {...attentionPrefs, work_space_order: order};
  workOrderSaving = true; renderSide();
  try { await act('attention_settings', {work_space_order: order}); }
  catch (e) {
    attentionPrefs = {...attentionPrefs, work_space_order: previous};
    toast('工作区顺序没有存下来，请再试一次。');
  } finally { workOrderSaving = false; renderSide(); }
}
function wireWorkSpaceDrag(button, space) {
  button.draggable = !workOrderSaving;
  button.setAttribute('aria-keyshortcuts', 'Alt+ArrowUp Alt+ArrowDown');
  button.ondragstart = e => {
    if (workOrderSaving || e.target.closest('.rename,.del,.add-lane')) return e.preventDefault();
    draggedWorkSpace = space.id;
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/leswi-space', space.id);
  };
  button.ondragover = e => {
    if (!draggedWorkSpace || draggedWorkSpace === space.id || workOrderSaving) return;
    e.preventDefault(); e.dataTransfer.dropEffect = 'move';
    const after = e.clientY > button.getBoundingClientRect().top + button.offsetHeight / 2;
    button.classList.toggle('drop-before', !after); button.classList.toggle('drop-after', after);
  };
  const clear = () => document.querySelectorAll('#spaces .drop-before,#spaces .drop-after')
    .forEach(b => b.classList.remove('drop-before', 'drop-after'));
  button.ondragleave = clear;
  button.ondragend = () => { draggedWorkSpace = ''; clear(); };
  button.ondrop = e => {
    if (!draggedWorkSpace || workOrderSaving) return;
    e.preventDefault();
    const source = draggedWorkSpace, after = e.clientY > button.getBoundingClientRect().top + button.offsetHeight / 2;
    draggedWorkSpace = ''; clear(); moveWorkSpace(source, space.id, after);
  };
  button.onkeydown = async e => {
    if (!e.altKey || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
    e.preventDefault();
    const work = sidebarSpaces().filter(s => !s.life), index = work.findIndex(s => s.id === space.id);
    const target = work[index + (e.key === 'ArrowUp' ? -1 : 1)];
    if (target) await moveWorkSpace(space.id, target.id, e.key === 'ArrowDown');
    document.querySelector('#spaces [data-space-id="' + CSS.escape(space.id) + '"]')?.focus();
  };
}
function renderSpaceCategory() {
  $('spaces').dataset.kind = spaceCategory;
  $('workTab').setAttribute('aria-pressed', String(spaceCategory === 'work'));
  $('lifeTab').setAttribute('aria-pressed', String(spaceCategory === 'life'));
  const hideLife = lifeHidden();
  $('lifeTab').hidden = hideLife;
  // Filtering a category must not hide the other rooms' news or continuing work.
  // Respect the privacy switch: hidden companion chats leave no badge or accessible count.
  const other = S.spaces.filter(s => s.id !== S.space.id);
  const workNews = other.filter(s => !s.life).reduce((n, s) => n + (s.news || 0), 0);
  const workRunning = other.filter(s => !s.life && s.working).length;
  const lifeUnread = hideLife ? 0 : other.filter(s => s.life).reduce((n, s) => n + (s.unread || 0), 0);
  for (const [id, count] of [['workNews', workNews], ['lifeUnread', lifeUnread]]) {
    $(id).textContent = count ? String(Math.min(count, 99)) + (count > 99 ? '+' : '') : '';
    $(id).hidden = !count;
  }
  $('workRunning').hidden = !workRunning;
  $('workTab').setAttribute('aria-label', `工作：${workNews} 条新消息，${workRunning} 个工作区进行中`);
  $('lifeTab').setAttribute('aria-label', `聊天：${lifeUnread} 条未读`);
}
function chooseSpaceCategory(kind) {
  spaceCategory = kind;
  renderSpaceCategory();
}
function showSidebar(on) {
  $('sidebar').classList.toggle('mobile-open', on);
  $('sidebarBackdrop').hidden = !on;
  $('sidebarToggle').setAttribute('aria-expanded', String(on));
  for (const id of ['main', 'progressPanel', 'drawer']) $(id).inert = on;
  if (on) $('workTab').focus(); else ($('sidebarToggle').checkVisibility() ? $('sidebarToggle') : $('workTab')).focus();
}
function renderSide() {
  if (categorySpace !== S.space.id) {
    categorySpace = S.space.id; spaceCategory = S.life ? 'life' : 'work';
  }
  if (S.space.life && lifeHidden()) setLifeHidden(false);
  if (lifeHidden()) spaceCategory = 'work';
  renderSpaceCategory();
  $('spaces').innerHTML = '';
  if (S.creation?.deferred) {
    const resume = document.createElement('button');
    resume.type = 'button'; resume.className = 'space deferred-creation';
    resume.textContent = deferredCreationText(S.creation.progress);
    const reading = liveReading(S.creation.progress);
    if (reading && reading.done < reading.total) {
      const bar = document.createElement('progress');
      bar.max = reading.total; bar.value = reading.done; bar.setAttribute('aria-label', '读取进度');
      resume.appendChild(bar);
    }
    resume.onclick = () => creationAction('resume').catch(e => toast(e.message));
    $('spaces').appendChild(resume);
  }
  const group = $('companionActions');
  const canUse = S.life && !S.creation;
  $('monthlyReviewMenu').hidden = !canUse || S.space.life !== 'single';
  $('newGroup').hidden = !canUse || (S.group_members || []).length < 2;
  group.hidden = $('monthlyReviewMenu').hidden && $('newGroup').hidden;
  if (group.hidden) group.open = false;
  let lifeHead = false;
  const hideLifeRows = lifeHidden();
  for (const s of sidebarSpaces()) {
    if (s.life && hideLifeRows) continue;
    if (s.life && !lifeHead) {
      const h = document.createElement('div');
      h.className = 'life-head'; h.textContent = '陪伴区'; $('spaces').appendChild(h);
      lifeHead = true;
    }
    const b = document.createElement('button');
    b.className = 'space' + (s.life ? ' life' : '') + (s.id === S.space.id ? ' current' : ''); b.textContent = s.name; b.title = s.name;
    b.dataset.spaceId = s.id;
    if (s.life) {
      const members = s.members || [];
      const picture = members.length === 1 ? avatar(members[0], 36)
        : `<span class="companion-group-avatar" aria-hidden="true">${members.slice(0, 4).map(m => avatar(m, 16)).join('') || '聊'}</span>`;
      b.innerHTML = `${picture}<span class="companion-info"><span class="companion-name" data-i18n-skip>${esc(s.name)}</span><small class="companion-preview"${s.preview ? ' data-i18n-skip' : ''}>${esc(s.preview || '还没有消息')}</small></span>`;
    } else wireWorkSpaceDrag(b, s);
    if (s.life && s.unread && s.id !== S.space.id) { const dot = document.createElement('span'); dot.className = 'dot'; dot.textContent = s.unread; b.appendChild(dot); }
    // The other open room keeps running while the user is here: show that it works, and that something came back.
    if (!s.life && s.id !== S.space.id && (s.news || s.working)) {
      const tag = document.createElement('span'); tag.className = s.news ? 'dot' : 'working-tag';
      tag.textContent = s.news ? s.news : '工作中'; b.appendChild(tag);
    }
    if (!s.life && s.id === S.space.id) {  // a side thread is opened from the space it is in (user 2026-11-19: easier to see)
      b.insertAdjacentHTML('beforeend', '<span class="lane-workers" data-lane=""></span>');
      const add = document.createElement('span'); add.className = 'add-lane'; add.textContent = '＋'; add.title = '另开一条附栏，和主栏分开聊';
      add.onclick = e => { e.stopPropagation(); newLane(); };
      b.appendChild(add);
    }
    if (s.life_type !== 'single') {
      const pen = document.createElement('span'); pen.className = 'rename'; pen.textContent = '✎'; pen.title = '改名';
      pen.onclick = e => { e.stopPropagation(); renameSpace(s); };
      b.appendChild(pen);
    }
    if (s.id !== 'default') {  // the first space stays (spaces.py)
      const del = document.createElement('span'); del.className = 'del'; del.textContent = '✕'; del.title = '删除这个空间';
      del.onclick = e => { e.stopPropagation(); removeSpace(s); };
      b.appendChild(del);
    }
    b.onclick = () => { if ($('sidebar').classList.contains('mobile-open')) showSidebar(false); return s.id === S.space.id ? openLane('') : switchSpace(s.id); };  // the space row is its main thread
    $('spaces').appendChild(b);
  }
  if (laneSpace === S.space.id) renderLanes();  // (on a switch, loadThread draws them once the old space's are dropped)
  $('members').innerHTML = '';
  const shown = S.members.filter(connected);
  // A companion chat says who is missing and why, not 「添加成员」 (2026-12-06: 瑶 was only unticked in settings).
  const absent = S.life ? [...(S.life_absent || []).map(a => ({...a, fix: a.plugin ? 'plugin' : ''})),
    ...S.members.filter(m => !connected(m)).map(m => ({id: m.id, label: m.label, why: m.status + '，她用的模型还没接上', fix: 'member'}))] : [];
  for (const a of absent) {
    const box = document.createElement('button'); box.className = 'member-connect';
    const how = {plugin: '去「技能和插件」里处理', member: '去「成员」里登录或填密钥'}[a.fix] || '可以重新导入角色卡，或删掉这个聊天';
    box.innerHTML = `${avatar(a.id, 24)}<span><b><span data-i18n-skip>${esc(a.label)}</span>：<span>${esc(a.why)}</span></b><small>${how}</small></span>`;
    box.onclick = a.fix === 'plugin' ? openPluginSettings
      : a.fix === 'member' ? openMemberSettings : null;
    box.disabled = !a.fix;
    $('members').appendChild(box);
  }
  if (S.life && !shown.length && !absent.length) {  // a companion chat with no card for it at all: cards are plugins, not members
    const add = document.createElement('button'); add.className = 'member-connect';
    add.innerHTML = `${Brands.mark('add')}<span><b>还没有陪伴成员</b><small>去「技能和插件」里启用或导入角色卡</small></span>`;
    add.onclick = openPluginSettings;
    $('members').appendChild(add);
  } else if (!shown.length && !absent.length) {  // nobody connected yet (a new user): one box that leads to adding a member (user 2026-11-22)
    const add = document.createElement('button'); add.className = 'member-connect';
    add.innerHTML = `${Brands.mark('add')}<span><b>添加成员</b><small>接入一个 AI，就能开始聊天</small></span>`;
    add.onclick = openMemberSettings;
    $('members').appendChild(add);
  }
  const space = S.space.id;
  for (const m of shown) {
    const key = space + '\n' + m.id;
    const saving = pendingMemberEnables.has(key), enabled = pendingMemberEnables.get(key) ?? m.enabled;
    const row = document.createElement('div'); row.className = 'member';
    const state = m.busy ? '忙' : m.status || '';  // what she is on shows above the input box, not as a long line here
    // ok is null until the login check answers: grey, not green, so nobody looks reachable before it is known.
    const cls = m.busy ? 'work' : m.ok === false ? 'bad' : !enabled ? 'off' : m.ok == null ? 'unknown' : 'ok';
    const said = { work: '忙', bad: '连不上', off: '没勾选', unknown: '检查中', ok: '空闲' }[cls];
    // A dot on the avatar says who is working at a glance; the words stay on hover (second-version layout, 2026-11-17).
    const tip = (m.busy && m.task ? '忙：' + m.task : state) + (enabled ? '' : '（没勾选，不会被邀请）');
    row.className = 'member ' + cls; row.title = tip;
    row.innerHTML = `<input type="checkbox"${enabled ? ' checked' : ''}${saving ? ' disabled' : ''} aria-label="邀请 ${esc(m.label)}" title="勾选的成员才会被邀请">`
      + `<div class="member-main"><button class="member-choice" ${m.can_choose_model ? '' : 'disabled'} aria-label="${esc(m.label)}：${said}。设置模型和思考强度"><span class="av-dot">${avatar(m.id, 24)}<i class="state-dot ${cls}"></i></span>`
      // a model may be called anything: its name stays as written, the effort beside it is the window's
      + `<span class="member-info"><span class="name">${esc(m.label)}</span><small class="member-model" data-i18n-skip-title title="${esc(m.selected_model || window.I18N?.t('渠道默认') || '渠道默认')} · ${esc(window.I18N?.t(effortLabel(m.effort)) || effortLabel(m.effort))}">${m.selected_model ? asWritten(m.selected_model) : '<span>渠道默认</span>'} · <span class="member-effort">${esc(effortLabel(m.effort))}</span></small></span></button>`
      + `<button class="member-quota" data-quota="${esc(m.id)}" hidden></button></div><span class="member-state">${esc(said)}</span>`
      // Healthy and still-checking members need no sign-in overlay; settings keeps every connection option.
      + (m.ok === false ? `<button class="mini">${m.api || m.by_key ? '密钥' : '登录'}</button>` : '');
    const updateModelTip = () => {
      const t = text => window.I18N?.t(text) || text;
      row.querySelector('.member-model').title = `${m.selected_model || t('渠道默认')} · ${t(effortLabel(m.effort))}`;
    };
    row.addEventListener('pointerenter', updateModelTip);
    row.addEventListener('focusin', updateModelTip);
    const checkbox = row.querySelector('input');
    checkbox.onchange = async () => {
      const on = checkbox.checked;
      pendingMemberEnables.set(key, on);
      checkbox.disabled = true;
      try {
        await act('enable', { member: m.id, on, space });
        if (S.space.id !== space) return;
        const current = S.members.find(x => x.id === m.id);
        if (current) current.enabled = on;
        if (S.life) await refresh();
      } catch (e) { toast('没改成：' + e.message); }
      finally {
        pendingMemberEnables.delete(key);
        if (S.space.id === space) renderSide();
      }
    };
    const reconnect = row.querySelector('.mini');
    if (reconnect) reconnect.onclick = () => m.builtin ? openConnect(m)
      : m.api ? openMemberSettings() : act('login', { member: m.id }).catch(e => toast(e.message));
    row.querySelector('.member-choice').onclick = () => openMemberModels(m);
    row.querySelector('.member-quota').onclick = () => openStats();
    $('members').appendChild(row);
  }
  renderMemberQuotas();
}
// Not installed, not signed in, no key: not listed and not invited (members.py NOT_SET_UP, follow_status).
// Unknown (still checking) counts as connected, so nobody already set up blinks out at start.
const NOT_SET_UP = ['未安装', '未登录', '未填密钥'];
function connected(m) { return !(m.ok === false && NOT_SET_UP.includes(m.status)); }
function openMemberSettings() { settingsTop = null; settingsTab = 'members'; return openSettings(true); }
function openPluginSettings() { settingsTop = null; settingsTab = 'addons'; addonsTab = 'plugins'; openSettings(); }
async function uploadMemberAvatar(member, file, space) {
  const r = await fetch(spacePath('/api/avatar?member=' + encodeURIComponent(member), space), {
    method: 'POST', headers: {'X-Leswi-Token': TOKEN}, body: file,
  });
  if (!r.ok) throw new Error((await r.json()).error);
}
async function openPhotoAlbum(member, space) {
  const opened = dialogTurn;
  const album = await act('companion_photos', { member, space });
  if (S.space.id !== space || opened !== dialogTurn || $('modal').hidden) return;
  const endpoint = spacePath('/api/companion-photo?member=' + encodeURIComponent(member), space);
  const imageUrl = file => endpoint + '&file=' + encodeURIComponent(file) + '&t=' + encodeURIComponent(TOKEN);
  await dialog(`<h2>她的照片</h2>
    <p class="muted">拍照时会带上原始参考。你点过「这张好」以后，也会带上最近一次获赞的照片。</p>
    <div class="pics">${album.photos.map(file => `<figure><img src="${esc(imageUrl(file))}" alt="参考照片" data-i18n-alt width="112">
      <figcaption>${file === album.original ? '原始参考' : `<button data-original-photo="${esc(file)}">设为原始参考</button>`}</figcaption></figure>`).join('')}</div>
    <div class="row"><button class="ghost" id="addReferencePhotos">添加照片…</button>
      <input type="file" id="referencePhotos" accept="image/png,image/jpeg" multiple hidden>
      <button class="ghost" id="backFromPhotoAlbum">返回设置</button></div>`, () => {
    const turn = dialogTurn;
    const refreshAlbum = () => turn === dialogTurn && openPhotoAlbum(member, space).catch(e => toast(e.message));
    const panel = $('dialog');
    panel.querySelectorAll('.pics img').forEach(img => img.onclick = () => Viewer.open(img));
    panel.querySelectorAll('[data-original-photo]').forEach(b => b.onclick = async () => {
      b.disabled = true;
      try { await act('companion_photos', { member, space, original: b.dataset.originalPhoto }); }
      catch (err) { toast(err.message); }
      refreshAlbum();
    });
    $('backFromPhotoAlbum').onclick = () => openSettings();
    $('addReferencePhotos').onclick = () => $('referencePhotos').click();
    $('referencePhotos').onchange = async e => {
      const button = $('addReferencePhotos');
      button.disabled = true;
      try {
        for (const file of e.target.files) {
          const r = await fetch(endpoint, { method: 'POST', headers: { 'X-Leswi-Token': TOKEN }, body: file });
          if (!r.ok) throw new Error((await r.json()).error);
        }
      } catch (err) { toast(err.message); }
      finally { button.disabled = false; refreshAlbum(); }
    };
  });
}
// The first-use guide (user 2026-11-28, the five screens of the 11-26 sketch): welcome, members, space, import, then
// the first chat. Leswi keeps the screen reached (web_guide), including when a connection change needs a restart.
function showFirstScreen() {
  if (location.hash) return;
  if (S.creation) { if (!S.creation.deferred) renderCreation(); }
  else if (S.appearance) renderGuideAppearance();
  else if (S.welcome) renderGuide().catch(e => toast(e.message));
}
const GUIDE_EXAMPLES = {
  work: ['帮我看看这个文件夹里有什么，能做点什么', '帮我写一个记每天待办的小网页', '帮我把一份文档整理成几条要点'],
  life: ['你好呀，先介绍一下你自己吧', '今天有点累，陪我聊一会儿', '你最近在忙些什么？'],
};
async function guideTo(step, draft) {
  const r = await act('welcome', {do: 'step', step, draft});
  S.welcome = r.welcome; return renderGuide();
}
// Login, keys and imports open the pages Leswi already has; the guide steps aside and comes back once they close.
// Back once the page asked for has opened and closed, or never opened at all (it failed to load, or was closed before
// the first look): the guide never waits on a window that is not there (Codex review 2026-11-28).
function guideAway(open) {
  const box = $('firstScreen');
  box.close();
  let settled = false;
  const back = setInterval(() => {
    if (!$('modal').hidden || !settled || pageComing) return;
    clearInterval(back);
    if (box.open || !S.welcome) return;  // a card just imported is a companion now: the fresh state lists her
    refresh().then(renderGuide).catch(e => toast(e.message));
  }, 400);
  Promise.resolve().then(open).catch(e => toast(e.message)).finally(() => { settled = true; });
}
async function guideRestart() {
  try { await act('welcome', {do: 'restart'}); } catch (e) { return toast(e.message); }
  $('firstScreen').innerHTML = '<h2>正在重新打开…</h2><p class="muted">连接设置将在新窗口生效，引导会接着往下走。</p>';
  closeOldWindow('Leswi 已经在新窗口里重新打开了，这个旧窗口可以关掉。');
}
const availablePresets = info => info.presets.filter(p => !p.replaces && !info.added.some(a => a.id === p.id));

async function addPreset(preset) {
  const key = preset.local ? '' : await ask(`添加 ${preset.label}`, `粘贴你的 ${preset.label} API 密钥（${preset.hint}）。只保存在这台电脑上并加密。`, '', true);
  if (!key && !preset.local) return false;
  await act('member', {do: 'add', preset: preset.id, key});
  return true;
}

async function addCustomMember() {
  const name = await ask('添加 API 服务', '给它起个名字（群里显示的名字，比如"通义"）。');
  if (!name) return;
  const base = await ask('添加 API 服务', '服务地址（兼容 OpenAI 接口，比如 https://api.example.com/v1；本机服务可以用 http://127.0.0.1:端口/v1）。');
  if (!base) return;
  const model = await ask('添加 API 服务', '模型名（按那家服务文档里写的填）。');
  if (!model) return;
  const key = await ask('添加 API 服务', '粘贴 API 密钥。只保存在这台电脑上并加密。本机服务没有密钥的话随便填一串字母。', '', true);
  if (!key) return;
  const vision = await confirmBox('能不能看图', '这个模型能看图片吗？不确定就选"取消"，以后它收到图片会请你用文字描述。');
  await act('member', {do: 'custom', label: name, base_url: base, model, key, vision});
  return name;
}

async function replaceMemberKey(id, name) {
  const key = await ask(`更换 ${name} 的密钥`, '粘贴新的 API 密钥。只保存在这台电脑上并加密。', '', true);
  if (!key) return;
  await act('member', {do: 'key', id, key});
  toast('新密钥已加密保存，从下一次回答起使用。');
}

function guideRow(id, info) {
  const b = info.builtin.find(x => x.id === id), m = info.connections.find(x => x.id === id);
  const added = info.added.find(x => x.id === id), preset = info.presets.find(x => x.id === id);
  const name = (b || added || preset || {label: id}).label;
  // GPT or Claude switched to a key, or back to her plan: saved, but the old way runs until Leswi opens again
  // (Codex review 2026-11-28); Codex switches at once (connector_codex).
  if (b && m && id !== 'codex' && !!added !== !!m.by_key)
    return {id, name, state: 'restart', said: added ? '已改用密钥，重新打开后生效' : '已改回订阅登录，重新打开后生效'};
  if (m && m.ok === true) return {id, name, state: 'ok', said: '已连上'};
  if (b && b.hidden) return {id, name, state: 'add', said: '还没添加', button: '添加'};
  if (b && !m) return {id, name, state: 'restart', said: '已添加，重新打开后可以登录'};
  if (b) return {id, name, state: 'todo', said: m.ok == null ? '检查中' : m.status || '还没连上', button: '登录或填密钥', member: m};
  if (added && added.has_key && !m) return {id, name, state: 'restart', said: '已填密钥，重新打开后可以用'};
  if (added && !preset?.local) return {id, name, state: 'todo', said: m?.status || '还没填密钥', button: '换密钥'};
  if (preset?.local) return {id, name, state: 'preset', said: m?.status || '这台电脑上的模型，不用密钥', button: '添加', preset};
  return {id, name, state: 'preset', said: '还没填密钥', button: '填密钥', preset};
}
// The three built-in members and the DeepSeek preset show their portraits. Other services use their settings badge.
function guideMark(id, info) {
  const preset = info.added.find(x => x.id === id)?.preset ?? id;
  if (info.builtin.some(b => b.id === id) || (id === 'deepseek' && preset === 'deepseek')) return avatar(id, 28);
  return Brands.mark(preset);
}
async function renderGuide() {
  const box = $('firstScreen'), g = S.welcome;
  if (!g) { box.close(); return; }
  const step = g.step || 1, back = '<button type="button" class="ghost" id="guideBack">上一步</button>';
  box.oncancel = e => e.preventDefault();
  if (step === 1) {
    box.innerHTML = `<h2 id="firstScreenTitle">欢迎使用 Leswi</h2><p class="muted">先把第一个 AI 成员加进来。</p>
      <div class="actions"><button type="button" class="primary" id="firstScreenAdd" autofocus>添加成员</button></div>`;
    $('firstScreenAdd').onclick = () => guideTo(2).catch(e => toast(e.message));
  } else if (step === 2) {
    const info = await api(spacePath('/api/settings'));
    if (S.welcome?.step !== 2) return;  // moved on while the settings were read
    const options = [...new Set([...info.builtin, ...info.added, ...availablePresets(info)].map(m => m.id))];
    const rows = options.map(id => guideRow(id, info));
    const ok = rows.some(r => r.state === 'ok'), restart = rows.some(r => r.state === 'restart');
    if (g.restarted && ok && !restart) return guideTo(3);  // reopened and someone is in: straight on (user 2026-11-28)
    box.innerHTML = `<h2>添加成员</h2><p class="muted">至少连上一个才能继续。可以用订阅登录、API 密钥或本机模型。</p>
      <div class="guide-members guide-available">${rows.map(r => `<div class="guide-member ${r.state}">${guideMark(r.id, info)}<span class="guide-member-text"><b data-i18n-skip>${esc(r.name)}</b>
        <small>${esc(r.said)}</small></span>${r.button ? `<button type="button" class="ghost" data-guide-member="${esc(r.id)}">${r.button}</button>` : ''}</div>`).join('')}
        <div class="guide-member">${Brands.mark('api')}<span class="guide-member-text"><b>其他 API 服务</b><small>兼容 OpenAI 接口的服务，或本机模型服务</small></span>
          <button type="button" class="ghost" id="guideCustom">添加</button></div></div>
      ${restart ? '<p class="muted">有连接设置需要重新打开 Leswi 才能生效。软件会回到这一步。</p>' : ''}
      ${ok || restart ? '' : '<p class="muted">登录好了或换了密钥，还是没显示已连上？换连法要重新打开才生效。<button type="button" class="ghost" id="guideReopen">重新打开</button></p>'}
      <div class="actions">${back}<button type="button" class="primary" id="guideNext" ${ok || restart ? '' : 'disabled'}>${restart ? '重新打开并继续' : '下一步'}</button></div>`;
    if ($('guideReopen')) $('guideReopen').onclick = guideRestart;
    $('guideCustom').onclick = () => guideAway(addCustomMember);
    box.querySelectorAll('[data-guide-member]').forEach(button => button.onclick = async () => {
      const r = rows.find(x => x.id === button.dataset.guideMember);
      if (r.state === 'add') {
        button.disabled = true;
        try {
          await act('member', {do: 'hide', id: r.id, hidden: false});
          await refresh();
        } catch (e) { toast('没加上：' + e.message); }
        return renderGuide().catch(e => toast(e.message));
      }
      if (r.member) return guideAway(() => openConnect(r.member));
      guideAway(() => r.preset ? addPreset(r.preset) : replaceMemberKey(r.id, r.name));
    });
    $('guideNext').onclick = () => restart ? guideRestart() : guideTo(3).catch(e => toast(e.message));
  } else {
    if (S.creation) return;
    if (g.step === 4 && g.kind === 'life') {
      const finish = async () => finishGuideChat(await act('welcome', {do: 'done'}));
      if (g.pending_import || g.prepared?.carry) {
        box.close();
        return openImportAssistant(S.space.id, 'life', finish, {welcome: true});
      }
      return finish();
    }
    const resuming = g.step === 4 || g.pending_card || g.importing;
    if (resuming) return creationAction('start', {kind: g.step === 4 ? g.kind : 'life', onboarding: true});
    box.innerHTML = `<h2 id="firstScreenTitle">建一个空间</h2>
      <div class="guide-kinds">
        <button type="button" class="ghost guide-kind" data-onboarding="work"><span><b>工作区</b><small>让 AI 帮你写代码、改文件、做东西</small></span></button>
        <button type="button" class="ghost guide-kind" data-onboarding="life"><span><b>陪伴区</b><small>和陪伴成员聊天、一起过日子</small></span></button>
      </div><p class="muted" id="guideError" role="alert"></p><div class="actions">${back}</div>`;
    for (const choice of box.querySelectorAll('[data-onboarding]')) choice.onclick = () =>
      creationAction('start', {kind: choice.dataset.onboarding, onboarding: true}).catch(guideError);
  }
  if ($('guideBack')) $('guideBack').onclick = () => guideTo(step - 1).catch(guideError);
  if (!box.open) box.showModal();
}
function guideError(e) {
  const error = $('guideError');
  if (error) error.textContent = e.message;
  else toast(e.message);
}
async function creationAction(what, data = {}, render = true) {
  if (what === 'page') {
    S.creation = (await act('space', {do: 'create_page', ...data})).creation;
    return;
  }
  if (spacePending || spaceBlocked()) return;
  if (what === 'start' && !S.creation) {
    activeWizard?.close();
    activeWizard = null;
  }
  const turn = spaceStart();
  let threadRead;
  try {
    saveDraft();
    const next = await act('space', {do: 'create_' + what, wizard: what === 'start', ...data});
    if (turn !== spaceTurn) return;
    threadRead = threadSeq;
    await showSpace(next);
  } finally { await spaceDone(); }
  if (S.creation && !S.creation.deferred) {
    if (render) return renderCreation();
    return;
  }
  const box = $('firstScreen');
  box.close();
  box.replaceChildren();
  if (!S.creation) {
    activeWizard?.close();
    activeWizard = null;
    if (S.welcome) return renderGuide();
  }
  if (what === 'restore') note('已找回默认工作区。');
  if (what === 'finish' && threadSeq === threadRead) await loadThread();
}
function closeCreation(saveView) {
  if (spacePending || $('creationClose')) return;
  const prompt = document.createElement('dialog');
  prompt.id = 'creationClose';
  prompt.className = 'dialog first-screen';
  prompt.setAttribute('aria-labelledby', 'creationCloseTitle');
  prompt.innerHTML = `<h2 id="creationCloseTitle">要怎么处理这次创建？</h2>
    <p class="muted">取消创建会停止这次处理并清理未完成的草稿。已保存的空间、角色和资料会保留。</p>
    <p class="muted">最小化会保留进度，可在侧栏继续。已开始的处理会在后台继续，可能产生用量。</p>
    <p class="muted" role="alert"></p>
    <div class="actions"><button type="button" class="ghost" data-creation-close="cancel">取消创建</button>
      <button type="button" class="primary" data-creation-close="defer" autofocus>最小化</button></div>`;
  const buttons = [...prompt.querySelectorAll('button')];
  for (const button of buttons) button.onclick = async () => {
    buttons.forEach(el => el.disabled = true);
    prompt.oncancel = e => e.preventDefault();
    try {
      const action = button.dataset.creationClose;
      if (action === 'defer') await saveView?.();
      await creationAction(action);
      prompt.close();
    } catch (e) {
      prompt.querySelector('[role="alert"]').textContent = e.message;
      buttons.forEach(el => el.disabled = false);
      prompt.oncancel = null;
    }
  };
  prompt.addEventListener('close', () => prompt.remove(), {once: true});
  document.body.appendChild(prompt);
  prompt.showModal();
}
async function finishGuideChat(r) {
  S.welcome = r.welcome;
  S.appearance = r.appearance;
  S.first_chat = r.first_chat;
  if (r.hidden_default && !S.hidden_default) {
    S.hidden_default = true;
    S.spaces = S.spaces.filter(s => s.id !== 'default');
    renderSide();
  }
  if (S.appearance) return renderGuideAppearance();
  const box = $('firstScreen');
  box.oncancel = null;
  box.close();
  const target = r.target || r.first_chat?.life;
  if (target && target !== S.space.id) return switchSpace(target);
  if (!lane && !$('thread').querySelector('.msg.user, .msg.ai')) showFirstChat();
}
function renderGuideAppearance(pendingMembers = S.appearance.members, onConfirm) {
  const box = $('firstScreen'), space = S.space.id;
  const members = S.avatar_members.filter(m => pendingMembers.includes(m.id));
  box.innerHTML = `<h2 id="firstScreenTitle">要换头像或名字吗？</h2>
    <form id="guideAppearance"><div class="guide-members">${members.map(m => `
      <fieldset class="guide-appearance" data-appearance-member="${esc(m.id)}">
        <legend>${asWritten(m.label)}</legend>
        <div class="row">${avatar(m.id, 40)}<label>名字 <input type="text" value="${esc(m.label)}" maxlength="12" data-i18n-skip></label></div>
        <label>更换头像 <input type="file" accept="image/png,image/jpeg"></label>
      </fieldset>`).join('')}</div>
      <p class="muted" role="alert" id="guideAppearanceError" hidden></p>
      <div class="actions"><button type="button" class="ghost" id="guideAppearanceSkip">先用当前形象</button>
        <button class="primary" type="submit">确认并继续</button></div></form>`;
  const form = $('guideAppearance'), skip = $('guideAppearanceSkip'), error = $('guideAppearanceError');
  const save = form.querySelector('[type="submit"]');
  const finish = async edit => {
    skip.disabled = save.disabled = true;
    error.hidden = true;
    try {
      if (edit) for (const row of form.querySelectorAll('[data-appearance-member]')) {
        const member = row.dataset.appearanceMember;
        const name = row.querySelector('[type="text"]'), image = row.querySelector('[type="file"]');
        if (name.value.trim() !== name.defaultValue) {
          await act('member_name', {member, name: name.value.trim(), space});
          name.defaultValue = name.value.trim();
        }
        if (image.files[0]) {
          await uploadMemberAvatar(member, image.files[0], space);
          image.value = '';
        }
      }
      if (onConfirm) return await onConfirm();
      const result = await act('welcome', {do: 'confirm_appearance', space});
      await refresh().catch(e => toast(e.message));
      await finishGuideChat(result);
    } catch (e) {
      error.textContent = e.message;
      error.hidden = false;
      skip.disabled = save.disabled = false;
    }
  };
  form.onsubmit = e => { e.preventDefault(); if (!save.disabled) finish(true); };
  skip.onclick = () => finish(false);
  box.oncancel = e => e.preventDefault();
  if (!box.open) box.showModal();
  form.querySelector('input')?.focus();
}
function showFirstChat(focus = true) {
  const old = $('firstChat'), f = S.first_chat;
  if (!f) return void old?.remove();
  const el = document.createElement('div');
  el.id = 'firstChat'; el.className = 'first-chat'; el.dataset.shows = JSON.stringify(f);
  if (f.kind === 'life' && !S.life) {
    el.innerHTML = f.life ? `<h2>陪伴成员准备好了</h2><p class="muted">和陪伴成员的聊天在左边的陪伴区。</p>
      <div class="first-chat-examples"><button type="button" class="ghost">去陪伴区</button></div>`
      : `<h2>还没有陪伴成员</h2><p class="muted">先导入一张角色卡，启用后左边会出现陪伴区，在那里开始第一段对话。</p>
      <div class="first-chat-examples"><button type="button" class="ghost">导入角色卡</button></div>`;
    el.querySelector('button').onclick = () => f.life ? switchSpace(f.life)
      : (settingsTop = null, settingsTab = 'addons', addonsTab = 'plugins', openSettings());
  } else {
    el.innerHTML = `<h2>Hi，开始你的第一段对话吧</h2><div class="first-chat-examples">${GUIDE_EXAMPLES[f.kind === 'life' ? 'life' : 'work']
      .map(t => `<button type="button" class="ghost">${esc(t)}</button>`).join('')}</div>`;
    el.querySelectorAll('button').forEach(b => b.onclick = () => { $('input').value = b.textContent; $('input').focus(); $('input').dispatchEvent(new Event('input')); });
  }
  if (old) old.replaceWith(el); else $('thread').appendChild(el);
  if (focus) $('input').focus();
}
// One sign-in's progress (web.py login_step): only the box still waiting on that ticket shows it; signed in, it closes.
function loginStep(d) {
  const wait = $('loginWait');
  if ($('modal').hidden || !wait || wait.dataset.ticket !== d.ticket) return;
  if (d.ok === true) { $('dialog').querySelector('[data-close]').click(); return; }
  if (d.text) wait.textContent = d.text;
  // failed: only signing in again helps; ran out of time: she may be in already, or closed that window.
  // retry: this box followed a sign-in already waiting on her window, which may have been closed meanwhile
  if (d.done || d.retry) $('loginRetry').hidden = false;
  if (d.done) $('loginAgain').hidden = !!d.failed;
}
// How a built-in member connects, from her name (user 2026-11-19): her plan's sign-in, or an API key.
// Codex keeps her command line either way; GPT and Claude by key go straight to the API (members.py add_preset).
function openConnect(m, space = S.space.id) {
  const act = actionsIn(space);
  const missing = m.status === '未安装';
  const preset = m.id === 'claude' ? 'anthropic' : 'openai';
  const now = m.by_key ? '现在用的是 API 密钥，按用量付费。' : m.ok === true ? '现在用的是订阅登录。' : '还没连上，下面两种选一种。';
  // Not installed: 「登录」 installs the official command line first, in the same window (user 12-09).
  const lack = !missing ? '' : m.id === 'claude' ? `这台电脑没装 Claude 命令行，点登录会先自动装好；用密钥不用装。`
    : `这台电脑没装 ${m.label} 命令行，点登录会先自动装好；用密钥也要先装好它。`;
  const keyNote = m.id === 'codex' ? '密钥交给 Codex 自己的命令行用，她的工具和做法都不变；你在别处用的 Codex 登录不受影响。'
    : m.id === 'claude' ? '用密钥直接连 Anthropic，不用装命令行。' : '用密钥直接连 OpenAI，不用网页登录。';
  // Whichever way she is signed in hides the other (user 2026-11-19); signed out, both show.
  const signedIn = !m.by_key && m.ok === true;
  const planName = m.id === 'gpt' ? '网页登录' : '命令行登录';
  const planWay = `<div class="connect-way" id="wayPlanBox"><b>${planName}</b><small>${signedIn ? '已经登录好了。' : '用你已经买的套餐，不另外花钱。'}</small>
      <div class="row"><button class="ghost" id="wayPlan">${m.by_key ? '退出密钥，改回' + planName : signedIn ? '重新登录' : '登录'}</button>${signedIn ? '<button class="ghost" id="wayShowKey">改用 API 密钥</button>' : ''}</div></div>`;
  const keyWay = `<div class="connect-way" id="wayKeyBox"${signedIn ? ' hidden' : ''}><b>API 密钥</b><small>${m.by_key ? '<span>已经在用密钥了。</span>' : ''}<span>${esc(keyNote)}</span><span>按用量付费。</span><span>${esc(m.key_hint)}。</span><span>只保存在这台电脑上。</span></small>
      <div class="row"><input id="wayKey" type="password" placeholder="${m.by_key ? '粘贴新密钥' : '粘贴 API 密钥'}" style="flex:1"><button class="primary" id="wayKeyOk">${m.by_key ? '换这个密钥' : '用这个密钥'}</button></div></div>`;
  // By key: only the key card, plus one line to leave it. Signed in: only the sign-in card.
  const body = m.by_key ? keyWay + `<div class="row"><button class="ghost" id="wayPlan">退出密钥，改回${planName}</button></div>`
    : planWay + keyWay;
  const installUrl = m.id === 'codex' ? 'https://developers.openai.com/codex/cli/' : m.id === 'claude' ? 'https://code.claude.com/docs/en/setup' : '';
  const install = missing && installUrl ? `<br><a id="wayInstall" href="${installUrl}" target="_blank" rel="noopener noreferrer"><span>官方安装说明（在浏览器中打开）</span> · ${installUrl}</a>` : '';
  dialog(`<h2>${esc(m.label)} 怎么连</h2><p class="muted"><span>${esc(now)}</span>${lack ? '<br><span>' + esc(lack) + '</span>' : ''}${install}</p>
    ${body}
    <div class="actions"><button class="ghost" data-close>关闭</button></div>`, close => {
    if ($('wayInstall')) {
      const openInstall = async e => {
        e.preventDefault();  // use the system browser, never navigate the app-mode window
        if (e.type === 'auxclick' && e.button !== 1) return;
        try { await act('member_install', {member: m.id}); }
        catch (e) { toast(e.message); }
      };
      $('wayInstall').onclick = $('wayInstall').onauxclick = openInstall;
    }
    if ($('wayShowKey')) $('wayShowKey').onclick = () => { $('wayKeyBox').hidden = false; $('wayPlanBox').hidden = true; $('wayKey').focus(); };
    $('wayPlan').onclick = async () => {
      const button = $('wayPlan'); button.disabled = true;
      try {
        if (!m.by_key) {
          // The box stays and says how the sign-in goes (user 2026-11-28: from the guide it just closed, the browser
          // went unseen and its notices landed in the chat behind the guide). It waits before the request goes out,
          // so an early error lands here; only this sign-in's events (its ticket) reach it, and it closes when she is in.
          const wait = (ticket, check, again) => {
            $('dialog').innerHTML = `<h2>${esc(m.label)} 怎么连</h2><p class="muted" id="loginWait" data-ticket="${ticket}">${check ? '<span>正在查有没有登上…</span>'
              : m.id === 'gpt' ? '<span>正在打开浏览器里的 ChatGPT 登录页…</span>' : `<span>正在打开 ${esc(m.label)} 的官方登录窗口…</span>`}</p>
              <p class="muted">${m.id === 'gpt' ? '<span>在浏览器里登录并点同意，完成后这里会自动关上。</span>' : '<span>在那个窗口里登录，完成后这里会自动关上。</span>'}<br><span>没看到窗口的话，看看任务栏。</span></p>
              <div class="actions"><button class="ghost" id="loginAgain" hidden>再查一次</button><button class="ghost" id="loginRetry" hidden>重新登录</button><button class="ghost" data-close>关闭</button></div>`;
            $('dialog').querySelector('[data-close]').onclick = close;
            $('loginAgain').onclick = () => start(true);
            $('loginRetry').onclick = () => start(false, true);  // only this one replaces a sign-in still waiting
            act('login', { member: m.id, ticket, check, again }).catch(e => loginStep({ticket, text: '没连上：' + e.message, done: true, failed: true}));
          };
          const start = (check, again = false) => wait(`${m.id}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`, check, again);
          start(false);
          return;
        }
        if (m.id === 'codex') {
          await act('member', { do: 'codex_unkey' });
          toast('Codex 换回订阅登录了。要是显示未登录，再点一次「登录」。');
        } else {
          await act('member', { do: 'remove', id: m.id });
          toast(`${m.label} 换回订阅登录，重新打开软件生效。`);
        }
        close(); await refresh();
      } catch (e) { toast('没改成：' + e.message); button.disabled = false; }
    };
    $('wayKeyOk').onclick = async () => {
      const key = $('wayKey').value.trim(), button = $('wayKeyOk');
      if (!key) { toast('先粘贴密钥。'); return; }
      button.disabled = true; button.textContent = '正在核对密钥…';
      try {
        if (m.id === 'codex') {
          await act('member', { do: 'codex_key', key });
          toast('Codex 改用密钥了，从下一次回答起生效。');
        } else if (m.by_key) {
          await act('member', { do: 'key', id: m.id, key });
          toast('新密钥已加密保存，从下一次回答起使用。');
        } else {
          await act('member', { do: 'add', preset, key });
          toast(`${m.label} 改用密钥了，重新打开软件生效。`);
        }
        close(); await refresh();
      } catch (e) { toast('没有保存：' + e.message); button.disabled = false; button.textContent = m.by_key ? '换这个密钥' : '用这个密钥'; }
    };
  });
}
function effortLabel(value) {
  return ({none: '关闭思考', minimal: '最低', low: '低', medium: '中', high: '高', xhigh: '很高', max: '最高', ultra: '超高'})[value] || '默认';
}
async function openMemberModels(member) {
  const space = S.space.id, act = actionsIn(space);
  if (member.busy) { toast('这个成员正在回答，请等它忙完后再切换。'); return; }
  toast('正在读取可选模型…');
  try {
    const info = await act('member_models', {member: member.id});
    dialog(`<h2>${esc(info.label)} 的模型设置</h2>
      <div class="row"><label for="memberModel">模型</label><select id="memberModel">${info.models.map(m => `<option value="${esc(m.model)}"${m.model ? ' data-i18n-skip' : ''}>${esc(m.label)}</option>`).join('')}</select></div>
      <div class="row" id="effortRow"><label for="memberEffort">思考强度</label><select id="memberEffort"></select></div>
      <div class="row" id="homeEffortRow"><label for="memberHomeEffort">在家</label><select id="memberHomeEffort"></select></div>
      <p class="muted" id="effortHint"></p><p class="muted">${S.home ? '「在家」是她在家里时用的思考强度，默认低；干活还用上面那一档。' : ''}仅修改这个成员，下次回答起生效，重新打开仍保留。模型能否使用取决于账号权限。</p>
      <div class="actions"><button class="ghost" data-close>取消</button><button class="primary" id="saveMemberModel">保存</button></div>`, close => {
        $('memberModel').value = info.model;
        const update = (effort = '', home = info.home_effort) => {
          const model = info.models.find(m => m.model === $('memberModel').value);
          const options = model.efforts.map(e => `<option value="${esc(e.value)}">${esc(e.label)}</option>`).join('');
          $('memberEffort').innerHTML = '<option value="">默认</option>' + options;
          $('memberEffort').value = model.efforts.some(e => e.value === effort) ? effort : '';
          // (only the efforts this model is known to take; low is the default when it takes it. Shown as model_choices
          // home_effort sends it: an effort this model does not take is the channel's default, never its first one)
          $('memberHomeEffort').innerHTML = '<option value="">默认</option>' + options;
          const takes = (v) => model.efforts.some(e => e.value === v);
          $('memberHomeEffort').value = home == null ? (takes('low') ? 'low' : '') : takes(home) ? home : '';
          $('effortRow').hidden = !model.efforts.length;
          $('homeEffortRow').hidden = !model.efforts.length || !S.home;  // the user build has no home (nohome.py)
          $('effortHint').textContent = model.efforts.length ? '只显示这个模型已确认支持的档位。'
            : S.home ? '当前模型未提供可确认的强度选项，干活和在家都使用渠道默认设置。' : '当前模型未提供可确认的强度选项，使用渠道默认设置。';
        };
        update(info.effort);
        $('memberModel').onchange = () => update();
        $('saveMemberModel').onclick = async () => {
          const button = $('saveMemberModel'); button.disabled = true;
          try {
            const home = $('homeEffortRow').hidden ? undefined : $('memberHomeEffort').value;   // (none to pick: left as it was)
            const settled = spaceSettled, names = nameTurn, opened = laneLocal, developer = devTurn;
            const next = await act('model_choice', {member: member.id, model: $('memberModel').value, effort: $('memberEffort').value,
              home_effort: home, open_lanes: laneSpace === S.space.id ? opened : []});
            close(); toast('已保存，下次回答起使用。');
            // A space, name, open tab or developer mode changed while the request was in flight.
            if (space !== S.space.id || spacePending || settled !== spaceSettled || names !== nameTurn || namesPending
                || opened !== laneLocal || developer !== devTurn) refresh();
            else await showSpace(next);
          } catch (e) { toast('没有保存：' + e.message); button.disabled = false; }
        };
      });
  } catch (e) { toast('无法读取模型：' + e.message); }
}
function renderLifeWait() {
  const status = $('lifeDeliveryStatus');
  const wait = S.life && S.life_wait?.text;
  if (!status) return;
  status.hidden = !wait;
  status.textContent = wait || '';
}

function renderTop() {
  renderLifeWait();
  $('stopAll').title = S.life ? '停止当前聊天的回答和任务；不是可恢复的暂停' : '停止当前工作区的回答和任务；不是可恢复的暂停';
  document.body.classList.toggle('companion-bubbles', !!S.life);
  document.body.classList.toggle('plain-life-chat', S.space.life === 'single' && !S.dev);
  $('openHome').hidden = !S.home;  // (the user build carries no home -- nohome.py)
  $('openPhone').hidden = !!S.life;
  $('spaceName').textContent = S.space.name || 'Leswi';
  // The life area is a chat with her: no answer modes, no working together, no project (window check 2026-10-27).
  document.querySelector('.mode-row').hidden = !!S.life;
  document.querySelector('.hint').textContent = S.life ? (S.space.life === 'group' ? '群里的人都看得到，工作那边的 AI 不会知道。' : 'Enter 发送，Shift+Enter 换行。这里说的话，工作那边的 AI 不会知道。')
    : 'Enter 发送，Shift+Enter 换行。输入框旁选好项目后照平常说就行，AI 只改选中的那个项目。';
  $('input').title = document.querySelector('.hint').textContent;
  placeholder();
  document.title = (S.window_title || 'Leswi') + (S.companion_test ? ' · 陪伴测试' : '') + (S.spaces.length > 1 ? ' · ' + S.space.name : '');
  syncWindowCaption();
  const p = $('project');
  p.hidden = !!S.life;  // the life area binds no project
  // The permission control follows the answer mode; backend confirmation and scope are unchanged.
  p.innerHTML = `<button id="powerBtn" role="switch" aria-checked="${!!S.power_on}" class="${S.power_on ? 'power-on' : ''}" title="打开后，工作成员每轮都能运行命令、跑测试、改文件，无需确认；改前自动存档，文件冲突时排队。陪伴成员不在其中。">`
    + `<span>最大权限：${S.power_on ? '开' : '关'}</span><i class="permission-track" aria-hidden="true"></i></button>`;
  p.title = '';
  $('powerBtn').onclick = async () => {
    const space = S.space.id;
    const on = !S.power_on;
    if (on && !await confirmBox('打开最大权限', '工作区的 AI（Codex、Claude、GPT、API 成员）每轮都可以不经确认运行命令、上网、改文件；改前自动存档，文件冲突时排队。陪伴成员不在其中。\n\n项目以外的改动退不回来；它们也有能力读到这台电脑上的密钥和记忆。确定打开吗？')) return;
    try { await act('power_all', { on, space }); toast(on ? '最大权限已打开（每轮生效）。' : '最大权限已关闭。'); } catch (e) { toast(e.message); }
    await refresh();
  };
  renderProject();
  const sel = $('mode'); sel.innerHTML = '';
  for (const m of S.modes) { const o = document.createElement('option'); o.value = m.id; o.textContent = m.label; o.title = m.hint; sel.appendChild(o); }
  sel.value = S.mode;
  modeTitle();
  renderTalking();
  renderHistView();
}
function renderHistView() {
  const hv = $('histView'); hv.innerHTML = '';
  for (const [v, t] of [['all', '全部消息'], ...(S.history_members || []).map(m => [m.id, m.label + ' 说的']), ['joint', '决定卡'], ['gallery', '画廊']]) {
    const o = document.createElement('option'); o.value = v; o.textContent = t; hv.appendChild(o);
  }
  hv.value = histView === 'files' ? 'all' : histView;
  if (!hv.value) { histView = 'all'; hv.value = 'all'; }  // that speaker has nothing in this space
}
// The speaker list was read only with the whole state, so a member's first reply in a new space was missing from it
// until a restart (review 2026-12-10). Opening the history asks again; a reply from someone not listed asks too.
// Answers can come back out of order: a list asked for earlier never replaces one asked for later, whether that came
// alone or with the whole state (Codex review 2026-12-10: an old read landing late took the new speaker away again).
let histMembersAsked = 0, histMembersShown = 0;
async function syncHistMembers() {
  const space = S.space.id, turn = histSpaceTurn, asked = ++histMembersAsked;
  let members;
  try { members = await api(spacePath('/api/history-members')); } catch (_) { return; }
  if (space !== S.space.id || turn !== histSpaceTurn || asked < histMembersShown || !Array.isArray(members)) return;
  histMembersShown = asked;
  S.history_members = members;
  renderHistView();
}
// "正在和 Codex 说 ✕": a message that names no one goes on to her; ✕ goes back to the window's mode (user decision 2026-10-28).
// Each tab has its own (user 2026-11-19): talking to Codex in a side tab, back there after the main one it is still Codex.
function talkingNow() {
  return S.life || !lane ? S.talking_to : (S.lane_talking_to || {})[lane] || null;
}
function setTalking(name, who) {
  if (name) S.lane_talking_to = { ...(S.lane_talking_to || {}), [name]: who }; else S.talking_to = who;
  if (name && !who) delete S.lane_talking_to[name];
}
function renderTalking() {
  const el = $('talking'), now = talkingNow(), here = S.life ? '' : lane, space = S.space.id;
  renderDiscussion();
  previewSoon();
  // Work recipients appear only inside the composer; life keeps its own conversation banner.
  el.hidden = !now || !S.life;
  if (!now || !S.life) { el.replaceChildren(); return; }
  el.innerHTML = `正在和 ${esc(now.label)} 说（没 @ 别人的消息都发给 ${esc(now.label)}；@别人或说"大家"就换）<button id="stopTalking" title="不再接着发给 ${esc(now.label)}，回到窗口的回答方式">✕</button>`;
  $('stopTalking').onclick = async () => {
    try { await act('stop_talking', { lane: here, space }); } catch (e) { return toast(e.message); }
    if (space === S.space.id) { setTalking(here, null); renderTalking(); }
  };
}
function placeholder() {
  const discussion = S.discussions?.[lane];
  $('input').placeholder = S.life ? '想说什么都可以…'
    : discussion?.concluding ? '正在整理讨论结论…'
    : discussion?.since ? '补充讨论，下一位成员会看到…'
    : S.mode === 'discuss' || discussion ? '输入议题，开始合作讨论…'
    : '输入消息…';
}
// "将发给：…" above the input box, worked out by the service as the message would be, before Enter (user decision
// 2026-11-19: seen, not guessed). Asked again a moment after typing stops; an older answer never overwrites a newer one.
let previewTimer = null, previewSeq = 0, previewContext = null;
// The list shows only the mode names; what each one does is on hover (user 2026-11-19: too crowded otherwise).
function modeTitle() {
  const m = (S.modes || []).find(x => x.id === S.mode);
  $('mode').title = m ? `${m.label}：${m.hint}` : '没 @ 人时这条消息怎么答';
}
// Names stay as written; each window word sits in its own piece so English can swap it (routing.preview parts).
function sendToHtml(r) {
  const p = r.parts;
  if (!p) return `<span>${esc(r.line || '')}</span>`;
  const names = p.names.length ? p.names.map(asWritten).join('<span>、</span>') : '<span>还没定</span>';
  return `<span>将发给：</span>${names}${p.how ? `<span>${esc(p.how)}</span>` : ''}<span class="send-reason" hidden><span>（</span><span>${esc(p.why)}</span><span>）</span></span>`;
}
function previewSoon() {
  placeholder();
  clearTimeout(previewTimer);
  const seq = ++previewSeq;
  const now = talkingNow();
  const context = JSON.stringify([S.space.id, !!S.life, S.life ? '' : lane, now?.member || null, now?.label || null]);
  // A different conversation clears its old target immediately. Typing in this one keeps the last
  // confirmed result until its replacement arrives, without flashing or announcing a loading label.
  if (context !== previewContext) {
    previewContext = context;
    if (S.life) { $('sendTo').replaceChildren(); $('sendTo').title = ''; }
    else renderRecipient(null);
  }
  if (S.life) return;
  previewTimer = setTimeout(async () => {
    try {
      const r = await act('preview', { text: $('input').value, talking_to: talkingNow() ? talkingNow().member : null, lane });
      if (seq === previewSeq) renderRecipient(r);
    } catch (e) { /* Keep this context's last confirmed result if the preview is unavailable. */ }
  }, 300);
}
function renderRecipient(result) {
  const el = $('sendTo'), now = talkingNow(), here = lane, space = S.space.id;
  // The service preview is authoritative; while waiting, only the confirmed follow-up target is shown.
  const text = result ? sendToHtml(result) : now ? `<span>将发给：</span>${asWritten(now.label)}` : '<span>正在确认收件人…</span>';
  el.innerHTML = `<span class="recipient-text">${text}</span>`;
  el.title = result?.line || '';
  if (now) {
    const stop = document.createElement('button'); stop.id = 'stopTalking'; stop.textContent = '×';
    stop.title = `不再接着发给 ${now.label}，回到窗口的回答方式`; stop.setAttribute('aria-label', stop.title);
    stop.onclick = async () => {
      try { await act('stop_talking', {lane: here, space}); }
      catch (e) { return toast(e.message); }
      if (S.space.id === space) { setTalking(here, null); if (lane === here) renderTalking(); }
    };
    el.appendChild(stop);
  }
}
// ----- the project tag beside the input box (roadmap 21) ----------------------------------------
// The service keeps one key per real folder; here case and slashes are enough to match its own strings back.
function projectKey(folder) { return String(folder || '').replace(/\//g, '\\').replace(/\\+$/, '').toLowerCase(); }
function currentProject() {
  return S && S.project ? (S.projects || []).find(p => projectKey(p.folder) === projectKey(S.project)) || null : null;
}
function projectName(folder) {
  const p = S && (S.projects || []).find(x => projectKey(x.folder) === projectKey(folder));
  return p ? p.name : String(folder || '');
}
function renderProject() {
  const space = S.space.id;
  const box = document.querySelector('.project-pick');
  box.hidden = !!S.life;  // the life area binds no project
  showRollback();
  if (S.life) return;
  const cur = currentProject(), btn = $('projectBtn');
  btn.innerHTML = cur ? '项目：' + asWritten(cur.name) : '未选项目';
  btn.classList.toggle('none', !cur);
  btn.title = (cur ? cur.folder + '\n' : '') + '选择这段对话使用的项目';
  const mark = on => on ? '✓ ' : '';
  $('projectPanel').innerHTML = '<div class="muted">选好项目后可以直接聊天，也可以在对话里交代任务。切换项目不会影响已开始的任务。</div>'
    + (S.projects || []).map(p => `<div class="proj${cur && cur.id === p.id ? ' current' : ''}">`
      + `<button data-pick="${esc(p.id)}" title="${esc(p.folder)}" data-i18n-skip>${mark(cur && cur.id === p.id)}${esc(p.name)}<small>${esc(p.folder)}</small></button>`
      + `<button class="mini-x" data-remove="${esc(p.id)}" title="移出清单：之后的消息不能再选它，文件和改动记录都保留">移出</button></div>`).join('')
    + `<div class="proj${cur ? '' : ' current'}"><button data-pick="">${mark(!cur)}<span>未选项目</span></button></div>`
    + '<button class="add" data-add>＋ 加一个项目…</button>';
  const panel = $('projectPanel');
  panel.querySelectorAll('[data-pick]').forEach(b => b.onclick = async () => { panel.hidden = true; await pickProject(b.dataset.pick); });
  panel.querySelectorAll('[data-remove]').forEach(b => b.onclick = async () => {
    panel.hidden = true;
    const p = S.projects.find(x => x.id === b.dataset.remove);
    if (!p || !await confirmBox('移出项目清单', `把「${p.name}」移出这个空间的项目清单吗？\n之后的消息不能再选它，还没开始的活会停下；文件、存档和改动记录都保留，可以再加回来。`)) return;
    try {
      const r = await act('project', { do: 'remove', id: p.id, space });
      if (S.space.id === space) { S.project = r.project; S.projects = r.projects; renderProject(); }
      toast(`已移出「${p.name}」`);
    }
    catch (e) { toast('没有移出：' + e.message); }
  });
  panel.querySelector('[data-add]').onclick = addProject;
}
async function pickProject(id) {
  const space = S.space.id;
  try {
    const r = await act('project', id ? { do: 'pick', id } : { do: 'clear' });
    if (S.space.id !== space) return false;
    S.project = r.project; S.projects = r.projects; renderProject(); return true;
  } catch (e) { toast('没有切换：' + e.message); return false; }
}
async function addProject() {
  const space = S.space.id, before = new Set((S.projects || []).map(p => p.id));
  $('projectPanel').hidden = true;
  const name = await ask('加一个项目', '给它起个叫法，输入框旁的项目标签和改动列表都用这个名字（比如"Leswi"、"跳跃游戏"）；空着就用文件夹名。下一步选文件夹。');
  if (name === null) return;
  try {
    const r = await act('project', { do: 'add', name: name.trim(), space });
    if (!r.ok || S.space.id !== space) return;
    S.project = r.project; S.projects = r.projects;
    const added = r.projects.find(p => !before.has(p.id));
    if (added) { await pickProject(added.id); toast(`已加上「${added.name}」，这条消息起改它`); }
    else { renderProject(); toast(r.already ? `选的这个文件夹就是清单里的「${r.already}」，没有再加一次` : '这个文件夹已经在清单里了'); }
  } catch (e) { toast('没有加上：' + e.message); }
}
// A member judged the message is about another listed project (roadmap 25): her judgement, not names matched here.
// Nothing is changed before the click; 切过去 moves the tag, then her request goes on there (max permissions off: the usual card).
let switchRequestRevision = 0;
function switchCard(d) {
  const space = S.space.id, act = actionsIn(space);
  const selector = `[data-switch="${CSS.escape(d.id)}"]`;
  if (document.querySelector(selector)) return;
  const el = document.createElement('div');
  el.className = 'msg note skill-ask'; el.dataset.switch = d.id;
  el.innerHTML = `${avatar(d.member, 22)} <b data-i18n-skip>${esc(d.label)}</b> 觉得这件事是「${esc(d.name)}」的，不是${d.from ? `「${esc(d.from)}」` : '"只聊天"'}的。切过去之前谁都不会动手。`
    + (d.what ? `<div class="skill-req">切过去后要做：${esc(d.what)}</div>` : '')
    + `<div class="row"><button class="primary" data-yes>切到「${esc(d.name)}」</button><button class="ghost" data-no>不切</button></div>`;
  const answer = async accept => {
    el.querySelectorAll('button').forEach(b => b.disabled = true);
    try {
      const r = await act('switch_answer', { id: d.id, accept });
      if (space === S.space.id) {
        S.switch_requests = (S.switch_requests || []).filter(card => card.id !== d.id);
        switchRequestRevision++;
        if (accept) { S.project = r.project; S.projects = r.projects; renderProject(); }
        const row = document.querySelector(selector)?.querySelector('.row');
        if (row) row.textContent = accept ? `已切到「${d.name}」，之后的消息也对它说。` : `没有切，还是${d.from ? `「${d.from}」` : '只聊天'}，不会去改「${d.name}」。`;
      }
    } catch (e) { el.querySelector('.row').textContent = e.message; }
  };
  el.querySelector('[data-yes]').onclick = () => answer(true);
  el.querySelector('[data-no]').onclick = () => answer(false);
  add(el);
}
// The chain limit stopped a call (groupchat._hold_call): who wanted to hand over to whom, and one button that sends
// her handover as it was (user 2026-11-09: "我不知下一个人是谁负责 我得自己找"). One click: the backend gives it out once.
function callCard(d, at) {
  const space = S.space.id, act = actionsIn(space);
  if (!d || (d.id && document.querySelector(`[data-held="${d.id}"]`))) return;
  const el = document.createElement('div');
  el.className = 'msg note skill-ask';
  if (d.id) el.dataset.held = d.id;
  if (d.discussion_since && !d.retry_decision) el.dataset.discussion = d.discussion_since;
  el.innerHTML = `${d.from ? avatar(d.from, 22) : ''} ${at ? esc(at) + ' ' : ''}`
    + `<div class="skill-req" data-i18n-skip>${esc(d.text || d.reason || '')}</div>`;
  if (d.resumable !== false && d.id && d.discuss) {  // a paused 讨论: go on, end, or one member writes a conclusion
    const members = (d.retry_decision ? null : S.discussions?.[d.lane]?.members) || d.discuss.map(m => m.id);
    const row = document.createElement('div'); row.className = 'row';
    row.innerHTML = (d.retry_decision ? '' : '<button class="primary" data-go>继续讨论</button> <button data-end>结束</button> ')
      + `<select data-who aria-label="选择写决定卡的成员">${discussionChoices(members)}</select>`
      + (d.retry_decision ? ' <button class="primary" data-sum>重写决定卡</button>' : ' <button data-sum>请她写决定卡</button>');
    el.appendChild(row);
    const select = row.querySelector('[data-who]'), write = row.querySelector('[data-sum]');
    if (d.retry_decision && [...select.options].some(o => o.value === d.to)) select.value = d.to;
    if (d.retry_decision) write.disabled = !select.options.length;
    const send = async (body, done) => {
      row.querySelectorAll('button, select').forEach(b => b.disabled = true);
      try { await act('call_resume', { id: d.id, ...body }); if (space === S.space.id) heldDone(d.id, done); }
      catch (e) {
        row.querySelectorAll('button, select').forEach(b => b.disabled = false);
        toast(e.message);
      }
    };
    if (!d.retry_decision) {
      row.querySelector('[data-go]').onclick = () => send({ choice: 'continue' }, d.to_label);
      row.querySelector('[data-end]').onclick = () => send({ choice: 'end' }, null);
    }
    write.onclick = () => send({ choice: 'conclude', member: select.value }, label(select.value));
  } else if (d.resumable !== false && d.id) {
    const row = document.createElement('div'); row.className = 'row';
    row.innerHTML = `<button class="primary" data-yes>让 ${esc(d.to_label || d.to)} 接着做</button>`;
    el.appendChild(row);
    row.querySelector('[data-yes]').onclick = async () => {
      row.querySelector('[data-yes]').disabled = true;
      try { await act('call_resume', { id: d.id }); if (space === S.space.id) heldDone(d.id, d.to_label); }
      catch (e) { row.textContent = e.message; }
    };
  }
  add(el);
}

function heldDone(id, to) {
  document.querySelectorAll(`[data-held="${id}"] .row`).forEach(r => r.textContent = to ? `已经交给 ${to}，她接着做。` : '讨论结束了。');
}
// A companion's slip for the work group (roadmap 30/31): the three fields exactly as they will be sent, what it costs,
// where the thing goes. One 确定 sends it and starts the work; 改一下 lets the user change the fields first; 不送 closes it.
const SLIP_FIELDS = [['需求', '要什么', 300], ['找谁', '想找谁（只是参考）', 40], ['完成标准', '怎样算完成', 300]];
function slipCard(d) {
  const act = actionsIn(S.space.id);
  if (document.querySelector(`[data-slip="${d.id}"]`)) return;
  const el = document.createElement('div');
  el.className = 'msg note skill-ask slip-card'; el.dataset.slip = d.id;
  el.innerHTML = `${avatar(d.member, 22)} <b data-i18n-skip>${esc(d.label)}</b> 想请工作群帮她做点东西。下面三栏原样递过去；点了确定，她本人也会去工作群串个门，当面说几句，说什么由她自己判断：`
    + SLIP_FIELDS.map(([k, name, max]) => `<label class="slip-field"><span>${esc(name)}</span>`
      + `<textarea data-field="${k}" maxlength="${max}" rows="2" readonly>${esc(d.slip[k] || '')}</textarea></label>`).join('')
    + `<div class="muted">要花的：${esc(d.cost)}<br>放到哪：${esc(d.where)}<br>她今天还能递 ${Number(d.left) || 0} 张。</div>`
    + `<div class="row"><button class="primary" data-yes>确定，送过去</button><button class="ghost" data-edit>改一下</button><button class="ghost" data-no>不送</button></div>`;
  const fields = () => Object.fromEntries([...el.querySelectorAll('[data-field]')].map(t => [t.dataset.field, t.value]));
  let edited = false;
  const answer = async accept => {
    el.querySelectorAll('button').forEach(b => b.disabled = true);
    try {
      const r = await act('slip_answer', edited && accept ? { id: d.id, accept, slip: fields() } : { id: d.id, accept });
      S.slip_requests = r.slips || [];
      el.querySelectorAll('textarea').forEach(t => t.readOnly = true);
      el.querySelector('.row').textContent = accept ? '已送到工作群，做好以后会放进陪伴区，她会自己告诉你。' : '没有送出，工作群不会知道这张单子。';
    } catch (e) {
      el.querySelectorAll('button').forEach(b => b.disabled = false);  // e.g. no work project yet: the card stays
      toast(e.message);
    }
  };
  el.querySelector('[data-yes]').onclick = () => answer(true);
  el.querySelector('[data-no]').onclick = () => answer(false);
  el.querySelector('[data-edit]').onclick = () => {
    edited = true;
    el.querySelectorAll('textarea').forEach(t => t.readOnly = false);
    el.querySelector('[data-edit]').hidden = true;
    el.querySelector('[data-yes]').textContent = '按改过的送过去';
    el.querySelector('textarea').focus();
  };
  add(el);
}
// The change list of the project on the tag: each change can be undone on its own, in its own project.
// A change mixed with another member's (both changed the project at once) shows why instead (user decision 2026-11-02).
function showRollback() {
  const b = $('rollback');
  b.hidden = !S || !!S.life || !currentProject();
  b.textContent = '改动列表';
  b.title = '看这个项目里 AI 改过什么，选一次退回';
}
async function openBuilds() {
  const space = S.space.id, act = actionsIn(space);
  const cur = currentProject();
  if (!cur) return toast('先在输入框旁选一个项目。');
  let r;
  try { r = await act('builds', { project: cur.id }); } catch (e) { return toast(e.message); }
  if (S.space.id !== space) return;
  const rows = r.builds.map(b => {
    const c = b.changes || {}, files = [...(c.added || []), ...(c.modified || []), ...(c.deleted || [])];
    const can = !!b.undo, state = b.why || '';  // the software's own checks (groupchat.builds_of): no button it would refuse
    return `<div class="build-row"><div><b>${esc(String(b.created).slice(5, 16))}</b> ${asWritten(label(b.member))} · 改了 ${files.length} 个文件${b.ok ? '' : ' · 没做完'}`
      + `<div class="muted">因为你说：${esc(String(b.trigger || '').replace(/\s+/g, ' ').slice(0, 60))}</div>`
      + (files.length ? `<div class="muted">${asWritten(files.slice(0, 6).join('、'))}${files.length > 6 ? '<span> 等</span>' : ''}</div>` : '')
      + (state ? `<div class="muted">${esc(state)}</div>` : '') + '</div>'
      + (can ? `<button class="ghost" data-undo="${b.id}" data-when="${esc(String(b.created).slice(5, 16))}">退回这次</button>` : '') + '</div>';
  }).join('') || '<p class="muted">这个项目还没有 AI 的改动记录。</p>';
  dialog(`<h2>「${esc(cur.name)}」的改动</h2>
    <p class="muted">${esc(cur.folder)}<br>退回只撤销那一次改到的文件，而且只在这个项目里退。那些文件后来又被改过的，整次都不退，并告诉你是哪些。</p>
    <div class="builds-list">${rows}</div><div class="actions"><button class="ghost" data-close>关闭</button></div>`, close => {
      $('dialog').querySelectorAll('[data-undo]').forEach(btn => btn.onclick = async () => {
        const id = Number(btn.dataset.undo), when = btn.dataset.when; close();
        if (!await confirmBox('退回这次改动', `把「${cur.name}」里 ${when} 那次改动退回吗？只撤销那一次改到的文件。`)) return;
        try { const x = await act('rollback', { id }); note(`已退回「${cur.name}」${when} 那次改动：恢复或删除了 ${x.count} 个文件。`); }
        catch (e) { toast('没有退回：' + e.message); }
      });
    });
}
function renderDiscussion() {
  const edit = $('discussionEdit'), current = S.discussions?.[lane];
  $('discussionMode').hidden = !!S.life || (S.mode !== 'discuss' && !current);
  edit.hidden = !current?.since;
  $('discussionModeLabel').hidden = !edit.hidden;
  edit.disabled = !!current?.concluding;
  if (!edit.hidden) edit.innerHTML = '<span>合作讨论中：</span>' + asWritten(current.members.map(label).join('、'));
}
function discussionChoices(members) {
  return members.filter(id => S.members.some(m => m.id === id && m.enabled))
    .map(id => `<option value="${esc(id)}" data-i18n-skip>${esc(label(id))}</option>`).join('');
}
function updateDiscussion(tab, state, defaults, mode) {
  S.discussions ||= {};
  if (state) S.discussions[tab] = state; else delete S.discussions[tab];
  if (defaults) S.joint_members = defaults;
  const modeChanged = mode && mode !== S.mode;
  if (modeChanged) {
    S.mode = $('mode').value = mode;
    modeTitle();
  }
  if (tab === lane || modeChanged) {
    renderDiscussion(); previewSoon();
    if (tab === lane && state?.since) {
      document.querySelectorAll(`[data-discussion="${state.since}"] [data-who]:enabled`).forEach(select => {
        const who = select.value;
        select.innerHTML = discussionChoices(state.members);
        if (state.members.includes(who)) select.value = who;
      });
    }
  }
}
function pickDiscussion(edit = false) {
  const space = S.space.id, tab = lane, current = S.discussions?.[tab];
  const enabled = S.members.filter(m => m.enabled && connected(m));
  const defaults = (edit ? current?.members : S.joint_members) || [];
  let chosen = defaults.filter(id => enabled.some(m => m.id === id));
  if (!defaults.length) chosen = enabled.map(m => m.id);
  if (!enabled.length) return toast('请先勾选可用的成员。');
  dialog(`<h2>${edit ? '调整讨论成员' : '选择讨论成员'}</h2><div class="discussion-members">`
    + enabled.map(m => `<label><input type="checkbox" value="${esc(m.id)}"${chosen.includes(m.id) ? ' checked' : ''}>${asWritten(m.label)}</label>`).join('')
    + `</div><div class="actions"><button class="ghost" data-close>取消</button><button class="primary" id="discussionSave">${edit ? '保存' : '开始'}</button></div>`, close => {
    const save = $('discussionSave');
    save.disabled = !chosen.length;
    $('dialog').querySelectorAll('input').forEach(input => input.onchange = () => {
      chosen = input.checked ? [...chosen, input.value] : chosen.filter(id => id !== input.value);
      save.disabled = !chosen.length;
    });
    save.onclick = async () => {
      if (space !== S.space.id || tab !== lane) return close();
      save.disabled = true;
      try {
        const r = await act('discussion_members', {space, lane: tab, members: chosen, since: edit ? current.since : null});
        if (space === S.space.id) updateDiscussion(tab, r.discussion, r.joint_members);
        if ($('discussionSave') === save) { close(); $('input').focus(); }
      } catch (e) { save.disabled = !chosen.length; toast(e.message); }
    };
  });
}
let devTurn = 0;
async function refresh() {
  const settled = spaceSettled, names = nameTurn, space = S?.space?.id, cards = buildRequestRevision;
  const imports = importCardRevision, opened = laneLocal, developer = devTurn;
  const addons = addonCardRevision, skills = skillRequestRevision, switches = switchRequestRevision;
  const speakers = ++histMembersAsked;
  const next = await api(statePath(space));
  // A switch can finish on the server before syncSpace shows it. A refresh started in that gap
  // still reads the old space, so only apply it if the page still shows the space it requested.
  if (space !== S?.space?.id || spacePending || settled !== spaceSettled || names !== nameTurn || namesPending) return;
  if (opened !== laneLocal || developer !== devTurn) return refresh();
  if (cards !== buildRequestRevision && next.space.id === S?.space?.id) next.build_requests = S.build_requests;
  if (imports !== importCardRevision && next.space.id === S?.space?.id) next.chat_import_cards = S.chat_import_cards;
  if (addons !== addonCardRevision && next.space.id === S?.space?.id) next.addon_install_cards = S.addon_install_cards;
  if (skills !== skillRequestRevision && next.space.id === S?.space?.id) next.skill_requests = S.skill_requests;
  if (switches !== switchRequestRevision && next.space.id === S?.space?.id) next.switch_requests = S.switch_requests;
  if (speakers < histMembersShown && next.space.id === S?.space?.id && !!next.dev === !!S.dev) next.history_members = S.history_members;
  else histMembersShown = Math.max(histMembersShown, speakers);
  await showSpace(next);
  if (!S.dev) document.querySelectorAll('.memory-trace').forEach(el => el.remove());
}

// ----- side threads (附栏, user decision 2026-11-19): the chat shows one lane at a time, and a message goes into it ------
let lane = '', laneSpace = null;  // the tab shown ('' the main one), and the space it is of
let threadNeedsRefresh = false;
// Said while Leswi opened, before this window listened (web_guide.opening_notes): shown once, when the main chat of the
// space it is about has loaded; a switch away or a failed read keeps it for that space (Codex review 2026-12-06).
let openingNotes = null;
let laneLocal = [];               // tabs opened here and not talked in yet; replace the list so late reads can be spotted
function statePath(space) {
  const params = new URLSearchParams();
  if (space !== undefined) params.set('space', space);
  if (laneLocal.length && laneSpace === S?.space?.id) {
    params.set('tabs_space', laneSpace);
    for (const name of laneLocal) params.append('open_lane', name);
  }
  return params.size ? '/api/state?' + params : '/api/state';
}
const laneNews = new Set();       // tabs where something was said since the user last looked
function laneNames() { return [...new Set([...(S.lanes || []), ...laneLocal])]; }
// A tab keeps the name it was opened with (its messages carry it); a renamed one shows the new name over it (lanes.rename).
function laneTitle(name) { return (S.lane_titles || {})[name] || name; }
// Side threads hang under their space in the side list, one indented row each, like layers (user 2026-11-19);
// the space row itself is the main thread. The life area keeps one chat: no rows there.
function renderLanes() {
  document.querySelectorAll('#spaces .lane-row').forEach(el => el.remove());
  const host = document.querySelector('#spaces .space.current');
  if (!host) return;
  host.classList.toggle('on', lane === '');
  host.classList.toggle('news', laneNews.has('') && lane !== '');
  if (S.life) return;
  let after = host;
  for (const name of laneNames()) {
    const b = document.createElement('button');
    b.className = 'lane-row' + (name === lane ? ' on' : '') + (laneNews.has(name) ? ' news' : '');
    const title = laneTitle(name);
    b.title = `附栏「${title}」：在这里说的话，成员就在这条附栏里接着聊`;
    b.setAttribute('aria-current', name === lane ? 'true' : 'false');
    const label = document.createElement('span'); label.className = 'lane-name'; label.textContent = title; b.appendChild(label);
    b.insertAdjacentHTML('beforeend', `<span class="lane-workers" data-lane="${esc(name)}"></span>`);
    const pen = document.createElement('span'); pen.className = 'lane-rename'; pen.textContent = '✎'; pen.title = '改名';
    pen.onclick = e => { e.stopPropagation(); renameLane(name); };
    b.appendChild(pen);
    const x = document.createElement('span'); x.className = 'lane-close'; x.textContent = '✕'; x.title = '关掉这条附栏（里面的话都留着）';
    x.onclick = e => { e.stopPropagation(); closeLane(name); };
    b.appendChild(x);
    b.onclick = () => openLane(name);
    after.after(b); after = b;
  }
  ProgressUI.renderLaneWorkers();
}
// Closing a tab deletes nothing (user 2026-11-19): what was said stays in the history and search, and a tab of the
// same name opened again shows it all.
async function closeLane(name) {
  // The user may switch space while asked or while the close is on its way: an answer of space A must not
  // overwrite the tabs of space B (GPT review 2026-11-19).
  const space = laneSpace;
  const moved = () => laneSpace !== space || S.space.id !== space;
  if (!await confirmBox('关掉附栏', `关掉附栏「${laneTitle(name)}」？\n\n只是收起这个标签，里面的话和记忆都不删：翻历史、搜索照样找得到。以后再开一个同名附栏，原来的话会回来。`)) return;
  if (moved()) return;
  try {
    if ((S.lanes || []).includes(name)) {
      const lanes = (await act('close_lane', { lane: name })).lanes;
      if (moved()) return;
      S.lanes = lanes;
    }
    const local = laneLocal.includes(name);
    if (local) laneLocal = laneLocal.filter(n => n !== name);
    laneNews.delete(name);
    if (lane === name) await openLane(''); else renderLanes();
    if (local && !moved()) await refresh();
  } catch (e) { toast(e.message); }
}
async function newLane() {
  const space = S.space.id;
  const name = String(await ask('开附栏', '附栏的名字（最多 20 个字）：', '') || '').trim().replace(/\s+/g, ' ');
  if (!name || space !== S.space.id) return;
  if (name.length > 20) return toast('附栏的名字最多 20 个字。');
  const titles = S.lane_titles || {};
  if (laneNames().includes(name) && !titles[name]) return openLane(name);  // a tab showing its own name: that one
  const renamed = Object.keys(titles).find(k => titles[k] === name);  // the name it shows now opens it
  if (renamed !== undefined) { if (!laneNames().includes(renamed)) laneLocal = [...laneLocal, renamed]; return openLane(renamed); }
  if (titles[name]) return toast(`「${name}」这个名字用过，那条附栏现在叫「${titles[name]}」。换一个名字，或开「${titles[name]}」。`);
  if (!laneNames().includes(name)) laneLocal = [...laneLocal, name];
  openLane(name);
}
async function renameLane(name) {
  const space = laneSpace;
  const title = String(await ask('附栏改名', '附栏的新名字（最多 20 个字）：', laneTitle(name)) || '').trim().replace(/\s+/g, ' ');
  if (!title || title === laneTitle(name) || laneSpace !== space || S.space.id !== space) return;
  if (title.length > 20) return toast('附栏的名字最多 20 个字。');
  if (laneNames().some(n => n !== name && (n === title || laneTitle(n) === title))) return toast(`已经有叫「${title}」的附栏了，换一个名字。`);
  const opened = laneLocal;
  try {
    const titles = (await act('rename_lane', {lane: name, title, open_lanes: opened})).lane_titles;
    if (laneSpace !== space || S.space.id !== space) return;
    if (opened !== laneLocal) return await refresh();
    S.lane_titles = titles; renderLanes(); previewSoon();
  } catch (e) { toast(e.message); }
}
async function openLane(name) {
  if (name === lane) return;
  lane = name; laneNews.delete(name); renderTalking();
  $('progressWaiting').hidden = true;
  if (histView === 'files' && !$('drawer').hidden) loadHistory(true);
  try { await loadThread(true); } catch (e) { toast(e.message); }
}
// An event of another tab: not shown here, its tab lights up (and is listed, if it is new).
function elsewhere(d) {
  if (!('lane' in d) || (d.lane || '') === lane) return false;
  if (d.lane && !(S.lanes || []).includes(d.lane)) S.lanes = [...(S.lanes || []), d.lane];
  laneNews.add(d.lane || ''); renderLanes();
  return true;
}

let threadSeq = 0;  // the newest loadThread: an older one coming back late must not fill the tab shown now
async function loadThread(jumpToLatest = false) {
  const seq = ++threadSeq;
  const space = S.space.id, switched = laneSpace !== space;
  threadNeedsRefresh = false;
  if (switched) {
    laneSpace = space; lane = ''; laneLocal = []; laneNews.clear();
    replyDrafts.clear(); workOpenings.clear(); renderTalking();
    // Seed once, before awaiting history. Later events can update or finish these drafts during the read.
    for (const draft of S.partials || []) replyDrafts.set(replyDraftKey(draft), draft);
  }
  renderLanes();
  const tab = S.life ? '' : lane;  // the input box shows this tab's own draft; what was typed stays with the tab left
  showAttachments(space);
  if (draftSpace === S.space.id && draftLane !== tab) { saveDraft(); openDraft(S.space.id, tab); }
  // Another tab of the same space leaves the panel as it is: S.progress may be minutes old, and drawing it made the
  // working cards vanish until the next poll (user 2026-11-19: only the chat in the middle changes).
  if (switched) ProgressUI.setState(S);
  for (const [id, entry] of sending) if (entry.failureShown) sending.delete(id);
  window.ImportedTranscript?.stop();
  $('thread').innerHTML = ''; $('working').innerHTML = '';
  for (const k of Object.keys(typing)) delete typing[k];
  for (const k of Object.keys(writing)) delete writing[k];
  for (const k of Object.keys(buildProgress)) delete buildProgress[k];
  const filter = '&lane=' + encodeURIComponent(JSON.stringify(tab));
  let items, kept, imported;
  // her single window opens on the newest imported chat (user 12-03), above the chat that happened here
  const importedHere = S.life && S.space.life === 'single' && !tab && window.ImportedTranscript;
  try {
    [items, kept, imported] = await Promise.all([
      api(spacePath('/api/messages?limit=60', space) + filter),
      api(spacePath('/api/notices?limit=30', space) + filter).catch(() => []),
      importedHere ? ImportedTranscript.load(space) : null,
    ]);
  }
  catch (e) {
    if (seq !== threadSeq || space !== S.space.id) return;
    threadNeedsRefresh = true;
    throw e;
  }
  if (seq !== threadSeq || space !== S.space.id) return;  // another tab (or space) was opened meanwhile
  // Live replies can beat the history read. Keep newer ones below it, and show saved ones only once.
  const arrived = $('thread').querySelectorAll(':scope > .msg.ai[data-message-id], :scope > .msg.ai[data-opening-for]');
  ProgressUI.reset(true);  // only tab notices are replayed here; the space's live cards stay in place
  $('progressWaiting').hidden = false;
  const first = items.length ? items[0].id : 0;
  const held = (S.held_calls || []).filter(h => (h.lane || '') === tab);
  const keptNote = n => {  // a call still held comes back as its card at this line; once sent or gone, only the line
    if (['review_feedback', 'relay_feedback'].includes(n.kind)) return requestFeedback(n.after, n.text);
    if (n.kind === 'plugin_start_failed') return requestFeedback(n.after, n.text, `plugin:${n.after}:${n.text}`);
    if (n.kind === 'tool_blocked') return requestFeedback(n.after, n.text, `blocked:${n.after}:${n.text}`);
    if (n.kind === 'voice_reply_failed') return;  // rendered with the reply, including when the reply is still being paced
    if (n.kind === 'opened_item') return note(n.text, 'kept', n.after);
    ProgressUI.context({kind: n.kind, member: n.member});
    const paused = n.kind === 'call_held' || n.kind === 'discussion_held';
    const h = paused && held.find(x => x.text === n.text && (!x.retry_decision || x.after === n.after)
      && !document.querySelector(`[data-held="${x.id}"]`));
    if (n.kind === 'call_stopped' || (paused && !h)) callCard({text: n.text, resumable: false}, n.created.slice(5, 16));
    else if (h) callCard(h, n.created.slice(5, 16)); else note(`${n.created.slice(5, 16)} ${n.text}`, n.kind === 'error' ? 'error' : 'kept');
    ProgressUI.context(null);
  };
  // only while the window still shows its first line: with more chat here than fits, the old block is not next to it
  const opening = importedHere && items.length < 60 ? ImportedTranscript.element(space, imported) : null;
  if (opening) add(opening);
  else if (!items.length) note(lane && !S.life ? `附栏「${laneTitle(lane)}」还没有消息。在这里说的话，成员会在这条附栏里接着聊，最近的聊天也只看这里；翻旧记录时所有附栏都能找到。`
                              : '你们聊过的内容会保存在这台电脑上，下次打开还在。');
  let k = 0;
  while (k < kept.length && items.length && kept[k].after < first) k++;  // older than what is shown
  for (const item of items) {
    for (; k < kept.length && kept[k].after < item.id; k++) keptNote(kept[k]);
    const workOpening = workOpenings.get(item.id);
    if (workOpening) add(workOpeningEl(item, workOpening));
    add(messageEl(item));
  }
  for (; k < kept.length; k++) keptNote(kept[k]);
  for (const el of arrived) {
    const id = Number(el.dataset.messageId || el.dataset.openingFor);
    if (items.some(item => item.id === id)) el.remove();
    else add(el);
  }
  const sent = [...sending.values()].filter(entry => entry.space === S.space.id && entry.lane === tab);
  // the guide's greeting, until the first line is sent: one that failed before it went out does not count
  if (!items.length && !tab && sent.every(entry => entry.failed)) showFirstChat();
  for (const entry of sent) {
    add(entry.el);
    if (entry.failed) showSendFailure(entry);
  }
  renderDispatching();
  for (const r of S.skill_requests || []) skillCard(r);  // still waiting for an answer
  for (const r of S.build_requests || []) buildCard(r);
  if (S.space.life !== 'single') for (const r of S.chat_import_cards || []) chatImportCard(r);
  for (const r of S.addon_install_cards || []) if ((r.lane || '') === tab) addonInstallCard(r);
  for (const r of S.switch_requests || []) switchCard(r);
  for (const r of held) callCard(r);  // held calls whose line is older than the notices shown (callCard skips shown ones)
  for (const r of S.slip_requests || []) slipCard(r);  // kept on disk: there again after reopening Leswi
  for (const draft of replyDrafts.values()) if (draft.lane === tab) {
    const el = writing[draft.execution || draft.member];
    if (el) add(el);  // Text received during the read belongs below the history.
    else showPartial(draft);
  }
  for (const m of S.members) if (m.busy) {
    const p = m.build_progress;
    if (p && (p.lane === undefined || p.lane === lane)) { buildProgress[m.id] = p; showBuildProgress(m.id); }
    else setTyping(m.id, S.life ? '正在打字' : '正在忙…');
  }
  if (openingNotes?.space === space && !tab) { openingNotes.notes.forEach(text => note(text)); openingNotes = null; }
  toBottom(switched || jumpToLatest);
}

// ----- engine events -----------------------------------------------------------------------------
const BUILD_STAGES = { tests: '测试没通过', import: '新版本载入失败', verify: '文件核对失败', lock: '另一次发布还在进行', source: '不是源码文件夹', version: '版本号冲突', unstable: '复制源码时一直有文件在改', unfinished: '有改到一半的改动' };
function renderDispatching() {
  const card = $('progressSending');
  if (card) card.hidden = !S || S.life || !Array.from(sending.values()).some(e => e.dispatching && e.space === S.space.id && e.lane === lane);
}
let sidebarPreviewTimer = null;
function onEvent(kind, d) {
  if (kind === 'companion_ping' || (['user', 'reply', 'gallery_ready'].includes(kind)
      && S?.spaces.some(s => s.life && s.id === (d.space || S.space.id)))) {
    clearTimeout(sidebarPreviewTimer);
    sidebarPreviewTimer = setTimeout(() => refresh().catch(() => {}), 150);
  }
  if (kind === 'send_routing') {
    const entry = sending.get(d.request_id);
    if (entry && !entry.failed) { entry.dispatching = true; renderDispatching(); }
    return;
  }
  const otherSpace = d.event_space !== undefined && d.event_space !== S?.space?.id;
  if (d.request_id && ['user', 'send_recorded', 'failed'].includes(kind)) {
    ProgressUI.interjectionResult?.(kind, d);
    const entry = sending.get(d.request_id);
    if (entry) {
      entry.dispatching = false;
      if (kind !== 'failed' || d.recorded) {
        for (const [id, prior] of sending) {
          if (id === d.request_id) break;
          if (prior.failed && prior.space === entry.space && prior.lane === entry.lane && prior.retryKey === entry.retryKey) {
            prior.el.remove(); sending.delete(id);
          }
        }
      } else entry.failed = true;
      renderDispatching();
    }
  }
  if (kind === 'send_recorded' || (otherSpace && !(kind === 'failed' && d.request_id))) {
    if (d.request_id && (kind === 'user' || kind === 'send_recorded')) {
      sending.get(d.request_id)?.el.remove(); sending.delete(d.request_id);
    }
    return;
  }
  if (kind === 'attention_event') { attentionEvent(d.kind, d.event); return; }
  if (kind === 'member_call_started') { ProgressUI.taskStarted(d.execution); ProgressUI.fetchProgress(true); return; }
  ProgressUI.context({kind: kind === 'notice' ? (d.kind || kind) : kind, member: d.member});
  switch (kind) {
    case 'user': {
      if (questionCardSpace !== S.space.id) {
        questionCardSpace = S.space.id;
        latestCardUser.clear();
      }
      const tab = d.lane || '';
      if (d.id > (latestCardUser.get(tab)?.id || 0)) latestCardUser.set(tab, {id: d.id, lane: tab, card_reply: d.card_reply});
      document.querySelectorAll('[data-question-card]').forEach(card => card.cardUserMessage(d));
      if (elsewhere(d)) {  // sent from a tab left meanwhile, or said to a member at work there
        const left = sending.get(d.request_id);
        if (left) { left.el.remove(); sending.delete(d.request_id); }
        break;
      }
      const route = !S.life && d.invited?.length ? '已分派：' + d.invited.map(label).join('、') : '';
      const entry = sending.get(d.request_id), el = messageEl({ id: d.id, member: null, text: d.text, files: d.files || [], session: d.session, route });
      const existing = Array.from($('thread').children).find(e => e.dataset.messageId === String(d.id));
      if (existing) {
        if (entry && entry.el.isConnected) entry.el.remove();
        if (d.restored_files) existing.replaceWith(el);
      }
      else if (entry && entry.el.isConnected) { entry.el.replaceWith(el); ProgressUI.seen(el); } else add(el);
      if (entry) sending.delete(d.request_id);
      if (S.dev && !S.life && d.route) note(d.route, 'route');
      break;
    }
    case 'talking_to': setTalking(d.lane || '', d.member ? d : null); renderTalking(); break;
    case 'decision_state':
      document.querySelectorAll(`[data-decision-id="${Number(d.id)}"]`).forEach(el => updateDecisionCard(el, d));
      break;
    case 'build_request':
      S.build_requests = [...(S.build_requests || []).filter(card => card.id !== d.id), d];
      buildRequestRevision++;
      buildCard(d);
      break;
    case 'chat_import_card':
      S.chat_import_cards = [...(S.chat_import_cards || []).filter(card => card.id !== d.id && card.id !== d.replaces), d];
      importCardRevision++;
      if (S.space.life === 'single') renderLifeImportCards();
      else chatImportCard(d);
      break;
    case 'chat_import_card_done': finishChatImportCard(S.space.id, d); break;
    case 'addon_install_card':
      S.addon_install_cards = [...(S.addon_install_cards || []).filter(card => card.id !== d.id), d];
      addonCardRevision++;
      if (!elsewhere(d)) addonInstallCard(d);
      break;
    case 'addon_install_done': finishAddonInstall(S.space.id, d); break;
    case 'switch_request':
      S.switch_requests = [...(S.switch_requests || []).filter(card => card.id !== d.id), d];
      switchRequestRevision++;
      switchCard(d);
      break;
    case 'slip_request': if (S.life) slipCard(d); break;
    case 'build_answered':
      finishBuildRequest(S.space.id, d.id,
        d.cancelled ? '已取消。' : d.replaced ? '这份分工已更新，请确认新的分工。' : '你同意了，她接着动手。');
      break;
    case 'thinking': setTyping(d.member, d.preparing ? '正在准备…' : d.drawing ? (d.count > 1 ? `正在同时画 ${d.count} 张（大约四十秒）` : '正在画图（大约四十秒）') : d.synthesising ? '正在把补充合进去定稿' : d.summarising ? '正在汇总大家的回答' : d.step === 'draft' ? '正在起草' : d.step === 'supplement' ? '正在看草稿写补充' : d.joint ? '正在和大家一起想' : d.building ? '正在改项目' : S.life ? '正在打字' : '正在回答'); markBusy(d.member, true); break;
    case 'fetch': if (S.dev) devNote([{theirs: label(d.member)}, ' ', '在翻记忆：', ...fetchPieces(d),
      ...(d.problems.length ? ['（请求有问题：', ...joined(d.problems, '；'), '）'] : [])]); break;
    case 'memory': {
      if (!S.dev) break;
      const timing = `（预先找相关${d.caught_up ? '赶上了' : '没赶上'}，等待 ${d.waited_ms} 毫秒）`;
      if (!d.trace) {
        devNote(['本轮翻开：', ...(d.lit.length ? joined(d.lit.map(n => `第 ${n} 章`), '、') : ['无']), timing]);
      } else if (showsMemoryTrace(d.trace)) {
        const found = Object.entries(d.trace.members).flatMap(([member, refs]) => ['\n', {theirs: label(member)}, ' · ', ...tracePieces(refs)]);
        devNote([d.trace.round ? `本轮检索 #${d.trace.round}` : '本轮检索', timing, ...found], 'dev memory-trace');
      }
      break;
    }
    case 'memory_delivery': {
      if (!showsMemoryTrace(d)) break;
      const round = d.home ? '家园' : d.round ? `本轮 #${d.round}` : '本次';
      const status = d.confirmed ? '已递给' : '未确认送达';
      const found = d.found ? ['\n', '检索', ' · ', ...tracePieces(d.found)] : [];
      ProgressUI.context({kind});
      devNote([round, ' · ', status, ' ', {theirs: label(d.member)}, ...found, '\n', ...(d.confirmed ? [] : ['拟递送', ' · ']), ...tracePieces(d.summary)], 'dev memory-trace');
      break;
    }
    case 'joint_draft': if (S.dev) devNote([{theirs: label(d.member)}, ' ', '的内部意见（只在开发者模式显示；原样存下，只有她自己能看）：', '\n', {theirs: d.text}]); break;
    case 'partial': {
      const key = replyDraftKey(d), draft = {...d, lane: replyLane(d)};
      if (d.held) {  // Keep showing the streamed text. The reply will retain only the opening.
        draft.keep = String(d.text || '');
        draft.text = replyDrafts.get(key)?.text || draft.keep;
      }
      if (String(draft.text || '').trim()) replyDrafts.set(key, draft);
      else replyDrafts.delete(key);
      if (!elsewhere(d) && !(d.held && writing[d.execution || d.member])) showPartial(draft);
      break;
    }
    case 'gallery_ready':
      if (histView === 'gallery' && !$('drawer').hidden) loadHistory(true).catch(e => toast(e.message));
      break;
    case 'life_delivery_status': S.life_wait = d; renderLifeWait(); break;
    case 'reply': {
      if (d.member && !(S.history_members || []).some(m => m.id === d.member)) syncHistMembers();
      if (d.standalone) {
        if (!elsewhere(d)) {
          add(messageEl(d));
          const samples = d.background_draw && (S.skill_requests || []).find(r => r.reply === d.id && r.status === 'choose');
          if (samples) skillCard(samples);
        }
        break;
      }
      if (!d.still_busy) { delete buildProgress[d.member]; setTyping(d.member, null); }
      const key = d.execution || d.member;
      const draftKey = replyDraftKey(d), live = replyDrafts.get(draftKey);
      replyDrafts.delete(draftKey);
      const opening = live?.opening ? (live.keep ?? live.text) : '';
      const hasOpening = Boolean(opening.trim());
      if (hasOpening && d.id) {
        workOpenings.set(d.id, opening);
        if (workOpenings.size > MAX_SHOWN) workOpenings.delete(workOpenings.keys().next().value);
      }
      if (elsewhere(d)) { dropPartial(key); break; }
      const draft = writing[key], done = messageEl(d);
      const prior = d.id && $('thread').querySelector(`.msg.ai[data-message-id="${Number(d.id)}"]`);
      if (prior) {
        if (hasOpening) prior.before(workOpeningEl(d, opening));
        if (live) dropPartial(key);
        prior.replaceWith(done); ProgressUI.seen(done);
      } else if (hasOpening) {
        if (draft?.isConnected) {
          draft.querySelector('.md').innerHTML = md(opening); wireCodeCopies(draft);
          draft.classList.remove('writing'); draft.dataset.openingFor = d.id;
        } else add(workOpeningEl(d, opening));
        delete writing[key]; add(done);
      } else if (draft?.isConnected) {
        draft.replaceWith(done); delete writing[key]; ProgressUI.seen(done);
      } else { delete writing[key]; add(done); }
       break;
    }
    case 'error': {
      replyDrafts.delete(replyDraftKey(d));
      dropPartial(d.execution || d.member);
      if (d.lane !== undefined && elsewhere(d)) break;
      if (!d.still_busy) { delete buildProgress[d.member]; setTyping(d.member, null); }
      let extra = '';
      if (d.attempts > 1) extra += `（已自动重试 ${d.attempts - 1} 次）`;
      if (d.resumable) extra += '\n改动做到一半停了。软件记下了已经改过的文件：说"接着做"会交给它继续完成，也可以在右上角"改动列表"里退回。';
      if (d.stopped) note(`${label(d.member)} ${d.text}${extra}`);  // the user pressed stop: not an error
      else note(`${label(d.member)}${d.joint ? ' 这次没能参与讨论' : ' 未能回答'}：${d.text}${extra}`, 'error');
      break;
    }
    case 'retry': setTyping(d.member, `连接断开了，${d.wait} 秒后自动重试（第 ${d.attempt} 次）`); break;
    case 'busy':
      // In her private chat the follow-up waits quietly; work-style busy/task notices interrupt the conversation.
      if (S.life && S.space.life === 'single') break;
      for (const m of d.members) note(`${label(m)} 正在忙` + (d.tasks[m] ? `（在做：${d.tasks[m].slice(0, 40)}）` : '')
        + ((d.queued || []).includes(m) ? '，这条先排着，她忙完就来回。' : '，这条消息它先不回。')); break;
    case 'build_blocked': if (!elsewhere(d)) note(d.text); break;
    case 'build_start': {
      if (elsewhere(d)) break;
      let t = d.checkpoint ? '已建存档点，改坏了可以在右上角"改动列表"里退回。' : '没有找到 git，这次没有存档点，不能一键退回；改动的文件会列出来。';
      if (d.skipped && d.skipped.length) t += `（${d.skipped.length} 个超过 20 MB 的大文件不在存档点里）`;
      if (d.unsaved && d.unsaved.length) t += `\n有 ${d.unsaved.length} 个文件当时读不了（可能被别的程序占用，或刚好被删），没存进存档点，退回时不会动它们：${d.unsaved.slice(0, 5).join('、')}${d.unsaved.length > 5 ? ' 等' : ''}`;
      note(`${label(d.member)} 要动手：${d.what || (S.members.find(m => m.id === d.member) || {}).task || '项目任务'}（${S.power_on ? '开着最大权限，直接开工' : '你已同意，开始动手'}）。开始修改项目「${projectName(d.project)}」，因为 ${label(d.member)} 提出要动手。${t}`);
      buildProgress[d.member] = { started: d.started, updated: d.started, activity: '' };
      showBuildProgress(d.member); break;
    }
    case 'build_progress':
      if (d.lane !== undefined && d.lane !== lane) break;
      if (!buildProgress[d.member]) buildProgress[d.member] = { started: d.started || d.updated };
      Object.assign(buildProgress[d.member], { activity: d.activity, updated: d.updated }); showBuildProgress(d.member);
      break;
    case 'build_done': {
      if (elsewhere(d)) break;
      delete buildProgress[d.member];
      setTyping(d.member, '正在整理回复');
      const c = d.changes, parts = [];
      for (const [k, n] of [['added', '新增'], ['modified', '修改'], ['deleted', '删除']]) if (c[k] && c[k].length) parts.push(`${n} ${c[k].length} 个：` + c[k].slice(0, 15).join('、') + (c[k].length > 15 ? '…' : ''));
      note(`${label(d.member)} 的实际改动（软件记录）：` + (parts.length ? parts.join('；') : '没有文件变化') + (d.problem ? '\n' + d.problem : '') + (d.mixed ? '\n' + d.mixed : ''));
      break;
    }
    case 'release_start': note('源码已改动，正在自动跑测试并准备新版本（需要几分钟，不影响继续聊天；进度在左下角"设置"旁边，准备好后点"升级"就能换上）…'); setTimeout(checkUpgrade, 1500); break;
    case 'release_done':
      checkUpgrade();
      if (d.ok) note((d.earlier ? '上次关闭前开始准备的' : '') + `新版本 ${d.version} 已准备好` + (d.tests && d.tests.ran ? `，${d.tests.count} 项测试通过` : '') + `。点左下角的"升级到 ${d.version}"就会换上（在托盘里退出 Leswi 再打开也一样）；如果新版打不开，会自动退回现在这一版。`);
      else note((d.earlier ? '上次关闭前开始准备的新版本没有发布：' : '没有发布新版本：') + `${BUILD_STAGES[d.stage] || '发布出错'}，现在用的版本不受影响。` + (S.dev && d.detail ? '\n' + String(d.detail) : ''), 'error');
      break;
    case 'working': markBusy(d.member, true, d.task); ProgressUI.taskStarting(d); break;
    case 'free':
      ProgressUI.taskFreed(d);
      replyDrafts.delete(replyDraftKey({...d, execution: d.execution || d.attention_execution}));
      if (d.execution) dropPartial(d.execution);
      else for (const [key, draft] of Object.entries(writing))
        if (draft.dataset.writingMember === d.member) dropPartial(key);
      if (!d.still_busy) { delete buildProgress[d.member]; setTyping(d.member, null); markBusy(d.member, false); }
      break;
    case 'status': {  // connected or not changes who is invited too (follow_status): then the whole state again
      const m = S.members.find(x => x.id === d.member); if (!m) break;
      const was = connected(m); m.ok = d.ok; m.status = d.text;
      if (was !== connected(m)) refresh(); else renderSide();
      if ($('firstScreen').open && S.welcome?.step === 2) renderGuide().catch(() => {});  // the guide's list follows too
      break;
    }
    case 'login_step': loginStep(d); break;  // whichever space it came from: the box waits in this window
    case 'notice':
      if (!elsewhere(d)) {
        if (['review_feedback', 'relay_feedback'].includes(d.kind)) requestFeedback(d.after, d.text);
        else if (d.kind === 'plugin_start_failed') requestFeedback(d.after, d.text, `plugin:${d.after}:${d.text}`);
        else if (d.kind === 'tool_blocked') requestFeedback(d.after, d.text, `blocked:${d.after}:${d.text}`);
        else note(d.text, '', d.kind === 'opened_item' ? d.after : undefined);
      }
      if (d.stop_invalidated) toast(d.text);
      break;
    case 'file_drag_error': toast('系统未能完成文件拖放，请重试。'); break;
    case 'call':
      if (!elsewhere(d)) {
        if (d.after && d.handoff_detail) addHandoffDetail($('thread').querySelector(`.msg.ai[data-message-id="${Number(d.after)}"]`), d.handoff_detail);
        mdNote(`${label(d.from)} 交给 ${Array.isArray(d.to) ? d.to.map(label).join(' 或 ') : label(d.to)} 接手：\n${d.what}`);
      }
      break;
    case 'discussion': updateDiscussion(d.lane || '', d.state, d.joint_members, d.mode); break;
    case 'call_held':
      S.held_calls = [...(S.held_calls || []).filter(h => h.id !== d.id), d];
      if (!elsewhere(d)) callCard(d);
      break;
    case 'call_stopped': if (!elsewhere(d)) callCard(d); break;
    case 'call_resumed':
      S.held_calls = (S.held_calls || []).filter(h => h.id !== d.id);
      heldDone(d.id, d.to ? (Array.isArray(d.to) ? d.to.map(label).join(' 或 ') : label(d.to)) : null);
      break;
    case 'unfinished': if (upgrade) { upgrade.unfinished = d.items || []; renderUpgrade(); } break;
    case 'skill_request':
    case 'skill_update':
      S.skill_requests = (S.skill_requests || []).filter(card => card.id !== d.id);
      if (!d.status || ['queued', 'drawing', 'choose'].includes(d.status)) S.skill_requests.push(d);
      skillRequestRevision++;
      if (!d.background || !elsewhere(d)) skillCard(d);
      break;
    case 'companion_ping': lifeBubble(d);  break;
    case 'renamed': refresh(); break;  // she took a name in the chat: the side and the @ list follow
    case 'space_news': {  // something happened in the work space the user is not looking at
      if (!hiddenLife(d.id)) toast(`「${d.name}」：${d.text}`);  // a hidden companion area says nothing
      refresh(); break;  // the dot and "工作中" come from the state
    }
    case 'compare_done':
      dialog(`<h2>${esc(d.label)}：新旧版本对比</h2><p class="muted">问的是：${esc(d.text)}（这次的回答没有记下来）</p>`
        + d.results.map(r => `<h3>${esc(r.model)}${r.actual && r.actual !== r.model ? `（实际：${esc(r.actual)}）` : ''} · ${r.seconds} 秒</h3>`
          + (r.error ? `<p class="muted">没能回答：${esc(r.error)}</p>` : `<div class="bubble">${md(r.text)}</div>`)).join('')
        + '<div class="actions"><button class="primary" data-close>看完了</button></div>');
      break;
    case 'avatar': {
      const m = S.members.find(x => x.id === d.member);
      if (m) m.avatar = d.url;
      const a = S.avatar_members.find(x => x.id === d.member);
      if (a) a.avatar = d.url;
      document.querySelectorAll('img.av').forEach(i => { if (i.dataset.av === d.member) i.src = d.url; });
      break;
    }
    case 'failed': {
      const entry = sending.get(d.request_id);
      const originSpace = d.event_space ?? entry?.space ?? S.space.id;
      const originTab = d.lane ?? entry?.lane;
      // An old send event may have lost its source already. It can still notify the window without entering a chat.
      const sameSpace = originSpace === S.space.id;
      const here = sameSpace && laneSpace === originSpace && (originTab === undefined ? !d.request_id : originTab === lane);
      const message = (d.recorded ? '消息已保存，后续处理出错：' : '这条消息没有发出去：') + d.text;
      if (entry && !d.recorded) {
        // An opened draft is read from the server again. Only put text back into the original visit's input.
        const back = here && entry.draftOpen === draftOpen && restoreDraft(entry.draft);
        entry.el.firstElementChild.insertAdjacentHTML('beforeend', '<div class="error">' + esc(back ? '这条消息没有发出去，字已放回输入框：' + d.text : message) + '</div>');
        showSendFailure(entry);
        greetAgain(entry);
      } else {
        if (entry) { entry.el.remove(); sending.delete(d.request_id); }
        if (here) note(message, 'error');
      }
      if (!here || (entry && !d.recorded && !entry.el.isConnected)) {
        let origin = S.spaces.find(s => s.id === originSpace)?.name;
        if (sameSpace && originTab && !S.life) origin = laneTitle(originTab);  // the main one is the space's row
        toast(origin ? `「${origin}」：${message}` : message);
      }
      break;
    }
    case 'restart': note(d.text, 'error'); $('send').disabled = true; break;
    case 'home_brake': note(`${label(d.member)}：${d.text}`, 'brake'); break;  // once per member until the user speaks
    case 'home_automation': homeAuto = d; renderHomePause(); break;
  }
  ProgressUI.context(null);
  ProgressUI.fetchProgress();
}
// ----- the home's automatic relay brake (user decision 2026-11-09) ---------------------------------
// The pause lives in the service (kept across restarts); this button only shows and flips it.
let homeAuto = null;
function renderHomePause() {
  const b = $('homePause');
  b.hidden = !homeAuto;
  if (!homeAuto) return;
  b.classList.toggle('paused', homeAuto.paused);
  // Both states stay in the top bar; pausing never moves the user's button.
  b.textContent = homeAuto.paused ? '家里接力已暂停 · 恢复' : '暂停家里接力';
  b.title = homeAuto.paused
    ? '现在指令做完不会自动叫醒成员，回报留到你下次找她时再看。恢复后不会把暂停期间的回报补跑。'
    : '在家里，指令做完会自动叫醒发指令的成员一次。暂停后不再自动叫醒；已经发出去的那一次回答收不回来。';
}
async function loadHomePause() {
  try { homeAuto = await api('/api/yard/automation'); } catch (e) { homeAuto = null; }
  renderHomePause();
}
async function flipHomePause() {
  const b = $('homePause'), pause = !(homeAuto && homeAuto.paused);
  b.disabled = true;
  try {
    homeAuto = await api('/api/yard/' + (pause ? 'pause' : 'resume'), {});
    toast(pause ? '家里的自动接力已暂停。' : '家里的自动接力已恢复；暂停期间的回报不补跑。');
  } catch (e) { toast((pause ? '没有暂停：' : '没有恢复：') + e.message); }
  b.disabled = false; renderHomePause();
}
// ----- the upgrade button beside 设置 (user request 2026-10-28) -------------------------------------------------
// Members' changes are held (user decision 2026-11-01): the button offers 发布新版 for them, and switches to a version that passed.
let upgrade = null;
const UPGRADE_STEPS = { copy: ['复制源码', .05], tests: ['跑测试', .85], verify: ['校验并放好新版本', .1] };
function minutes(s) { s = Math.max(0, Math.round(s)); return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${s % 60} 秒`; }
function upgradeBranch(u) {
  // One order, used both for what the button says and for what clicking it does (Codex 2026-11-13: with a half-done
  // change and a lock nobody owns at the same time, the button said 发布被挡住了 · 解除 and the click opened the
  // half-done dialog instead, which has no way to clear the lock).
  if (u.upgrading) return 'upgrading';
  if (u.ready) return 'ready';
  if (blocksPublish(u)) return 'blocked';
  if (u.preparing) return 'preparing';
  if (u.queued) return 'queued';
  if (u.unfinished && u.unfinished.length) return 'unfinished';
  if (u.failed) return 'failed';
  if (u.unreleased) return 'unreleased';
  return 'latest';
}
function renderUpgrade() {
  const u = upgrade, b = $('upgradeBtn'), p = $('upgradeProgress');
  if (!u) return;
  b.hidden = false; p.hidden = !u.preparing; b.className = 'upgrade'; b.disabled = false; b.title = '';
  switch (upgradeBranch(u)) {
    case 'upgrading': b.textContent = '正在重新打开…'; b.disabled = true; break;
    case 'ready':
      b.textContent = `升级到 ${u.ready}`; b.classList.add('ready');
      if (u.busy) { b.disabled = true; b.title = u.busy + '，等忙完再升级'; }
      break;
    // A lock nobody owns or a crashed keeper's ticket blocks the publish even while one is preparing or queued, so this
    // way in stays clickable there too (Codex 2026-11-13: it used to be hidden behind the disabled preparing button).
    case 'blocked':
      b.textContent = '发布被挡住了 · 解除'; b.classList.add('failed');
      b.title = blockedWhy(u) + (u.preparing ? '（正在准备新版本，但它过不去）' : u.queued ? '（等一下就开始准备，但它过不去）' : '');
      break;
    case 'preparing': b.textContent = '正在准备新版本'; b.disabled = true; break;
    case 'queued': b.textContent = '等一下就开始准备'; b.disabled = true; b.title = '等成员手上的改动停下来再开始'; break;
    case 'unfinished':
      b.textContent = '有改到一半的改动 · 先处理'; b.classList.add('failed');
      b.title = '成员中途停下，改过的文件还在源码里；处理完才能发布';
      break;
    case 'failed': b.textContent = '新版本没通过 · 查看原因'; b.classList.add('failed'); break;
    case 'unreleased':
      b.textContent = `有 ${u.unreleased} 处改动未发布 · 发布新版`; b.classList.add('ready');
      b.title = '发布时跑一遍测试（不含院子页面），通过就换上新版';
      break;
    default: b.textContent = '已是最新'; b.disabled = true; b.title = '现在的版本：' + u.version;
  }
  if (u.ready && u.unreleased) b.title = (b.title ? b.title + '；' : '') + `这一版之后还有 ${u.unreleased} 处改动未发布`;
  if (u.preparing) {
    // The bar only moves by steps the program really reached; inside the tests, last time's duration is the guess.
    const g = u.preparing, now = Date.now() / 1000, names = Object.keys(UPGRADE_STEPS);
    let done = names.slice(0, g.index).reduce((a, k) => a + UPGRADE_STEPS[k][1], 0);
    if (g.step === 'tests' && !g.queue && g.last_tests && g.step_started) done += Math.min((now - g.step_started) / g.last_tests, .95) * UPGRADE_STEPS.tests[1];
    $('upgradeBar').style.width = Math.round(done * 100) + '%';
    $('upgradeText').textContent = `第 ${g.index + 1}/${g.steps} 步：${UPGRADE_STEPS[g.step][0]}`
      + (g.queue ? ` · ${g.queue} · 已排队 ${minutes(now - g.step_started)}`
          : g.step === 'tests' && g.wait_seconds != null ? ` · 本次排队 ${minutes(g.wait_seconds)}` : '')
      + (g.started ? ` · 已用 ${minutes(now - g.started)}` : '')
      + (g.step === 'tests' && g.last_tests ? ` · 上次执行用了约 ${Math.ceil(g.last_tests / 60)} 分钟` : '')
      + (g.step === 'tests' && g.last_wait != null ? ` · 上次排队 ${minutes(g.last_wait)}` : '');
  }
  ProgressUI.release();
}
async function checkUpgrade() {
  const space = S?.space?.id, updateTurn = appUpdateTurn;
  try {
    const result = await act('ping');
    $('openPhone').classList.toggle('linked', !!result.phone);
    if (result.embed_recheck) window.recheckEmbedModel?.();
    if (space === S?.space?.id) { upgrade = result.upgrade || upgrade; renderUpgrade(); }
    if (updateTurn === appUpdateTurn) showAppUpdate(result.app_update);
  } catch (e) {}
}

let appUpdateVersion = '', appUpdateTurn = 0;
function showAppUpdate(version) {
  const button = $('appUpdateBtn');
  if (version && version !== appUpdateVersion) button.textContent = `Leswi 可更新到 ${version}`;
  appUpdateVersion = version || '';
  button.hidden = !appUpdateVersion;
  if ($('appUpdateDownload')) $('appUpdateDownload').hidden = !appUpdateVersion;
}
async function checkAppUpdate(button) {
  const status = $('appUpdateStatus');
  button.disabled = true;
  status.textContent = '正在检查 Leswi 更新…';
  let result;
  try { result = await act('app_update_check'); }
  catch (e) { result = null; }
  const state = result?.state;
  if (state === 'available' || state === 'current') {
    appUpdateTurn++;
    showAppUpdate(result.version);
  }
  status.textContent = {
    available: `Leswi ${result?.version} 已发布。`,
    current: '没有可用的 Leswi 更新。',
    unconfigured: 'Leswi 更新源尚未配置。',
  }[state] || '暂时无法检查 Leswi 更新，请稍后重试。';
  button.disabled = false;
}
async function openAppUpdate(fromSettings = false) {
  const version = appUpdateVersion, turn = histSpaceTurn;
  if (!version) return;
  if (await confirmBox('Leswi 有新版本', `Leswi ${version} 已发布。要在浏览器中打开下载页吗？`, '打开下载页', '稍后')) {
    try { await act('app_update_open', {version}); }
    catch (e) { toast(e.message); }
  }
  if (fromSettings && turn === histSpaceTurn && $('modal').hidden) openSettings();
}

// A publish lock that names nobody, or a ticket a crashed test keeper left behind, used to stop publishing (or every
// full-suite run on this machine) for good, with no way out (user 2026-11-13). The panel offers one place to look and
// to clear them — only after the process each one names is gone and its test tree has ended.
function blocksPublish(u) {
  return Boolean((u.lock && u.lock.state === 'unknown') || (u.test_queue && u.test_queue.length));
}
function blockedWhy(u) {
  const parts = [];
  if (u.lock && u.lock.state === 'unknown') parts.push(u.lock.why || '发布锁认不出是谁的');
  if (u.test_queue && u.test_queue.length) parts.push(`全套测试队列里有 ${u.test_queue.length} 张守护进程留下的票，整台电脑的全套测试都会被它挡住`);
  return parts.join('；');
}
function showBlocked(u) {
  const lock = u.lock || { state: 'none' }, queue = u.test_queue || [];
  const rows = [];
  if (lock.state !== 'none') {
    rows.push(`<li><b>发布锁</b>：${esc(lock.why || '')}`
      + (lock.can_clear ? '<div class="actions"><button class="primary" data-lock>清掉发布锁</button></div>' : '') + '</li>');
  }
  queue.forEach((t, i) => rows.push(`<li><b>测试队列的票</b> ${esc(t.ticket)}${t.keeper ? `（守护进程 ${t.keeper}）` : ''}：${esc(t.why || '')}`
    + (t.can_clear ? `<div class="actions"><button class="primary" data-ticket="${i}">清掉这张票</button></div>` : '') + '</li>'));
  const text = '清掉之前先确认：锁里或票里记的进程确实已经不在了，它启动的测试也没有一个还在跑。'
    + '查不出来的时候不给按钮——软件不替你猜，那些会写清楚要手动删掉哪个文件、先确认什么。';
  dialog('<h2>发布被挡住了</h2><p class="muted">' + esc(text) + '</p>'
    + (rows.length ? `<ul>${rows.join('')}</ul>` : '<p class="muted">现在没有挡着的锁或票了。</p>')
    + '<div class="actions"><button class="ghost" data-close>先不管</button></div>', close => {
      const again = async () => {
        try { upgrade = (await act('ping')).upgrade || upgrade; } catch (e) {}
        renderUpgrade();
        if (upgrade && blocksPublish(upgrade)) showBlocked(upgrade); else close();
      };
      const lockBtn = $('dialog').querySelector('[data-lock]');
      if (lockBtn) lockBtn.onclick = async () => {
        lockBtn.disabled = true;
        try { const r = await act('release_lock_clear'); note(r.why || '发布锁已清掉。'); } catch (e) { toast('没有清掉：' + e.message); }
        await again();
      };
      $('dialog').querySelectorAll('[data-ticket]').forEach(b => b.onclick = async () => {
        const item = queue[+b.dataset.ticket];
        b.disabled = true;
        try {
          const r = await act('test_queue_clear', { tickets: [item.ticket] });
          note(`已清掉测试队列里 ${(r.cleared || []).join('、') || '那张票'}：全套测试可以照常排队了。`);
        } catch (e) { toast('没有清掉：' + e.message); }
        await again();
      });
    });
}
async function doUpgrade() {
  const u = upgrade;
  if (!u) return;
  const branch = upgradeBranch(u);  // the same order the button was written with (Codex 2026-11-13)
  if (branch === 'blocked') return showBlocked(u);   // also while preparing or queued
  if (branch === 'unfinished') return showUnfinished(u);  // as the button says
  if (branch === 'failed') {
    const why = { tests: '测试没有全部通过', import: '新版本载入失败', verify: '文件核对失败' }[u.failed.stage] || '准备时出错';
    const blocked = blocksPublish(u);  // the blocked branch above already took that case; kept for the note it adds
    dialog(`<h2>新版本没通过</h2><p class="muted">${esc(why)}，所以没有换上，现在用的版本不受影响。成员改好之后，点“再发布一次”重新准备。</p>`
      + (blocked ? `<p class="muted">另外还有东西挡着发布：${esc(blockedWhy(u))}</p>` : '')
      + (S.dev && u.failed.detail ? `<pre><code>${esc(u.failed.detail)}</code></pre>` : '')
      + '<div class="actions">' + (blocked ? '<button class="ghost" id="unblock">解除挡着的锁或票</button>' : '')
      + (u.unreleased ? '<button class="ghost" id="publishAgain">再发布一次</button>' : '')
      + '<button class="primary" data-close>知道了</button></div>', close => {
        const again = $('publishAgain');
        if (again) again.onclick = () => { close(); doPublish(u); };
        const unblock = $('unblock');
        if (unblock) unblock.onclick = () => { close(); showBlocked(u); };
      });
    return;
  }
  if (branch === 'unreleased') return doPublish(u);
  if (branch !== 'ready') return;  // preparing, queued, upgrading, latest: the button is disabled and says so
  if (!await confirmBox('升级', `换上新版本 ${u.ready}：先保存，然后关掉这个窗口，几秒后自动打开新版本。\n新版本万一打不开，会自动退回现在的 ${u.version}。`)) return;
  try {
    // Wait for the last keystrokes to reach disk before the service starts shutting down.
    if (draftSpace && draftDirty) {
      // The same payload as saveDraft: without the tab, an aside's text overwrote the main tab's draft (Codex 2026-11-19).
      clearTimeout(draftTimer);
      const payload = {space: draftSpace, lane: draftLane, text: $('input').value, seq: nextDraftSeq()};
      draftCache.set(draftKey(payload.space, payload.lane), payload.text);
      await act('draft', payload);
      draftDirty = false;
    }
    await act('upgrade');
    upgrade = Object.assign({}, u, { upgrading: u.ready }); renderUpgrade();
    note(`正在保存并换上新版本 ${u.ready}，窗口会关掉再自动打开…`);
    $('send').disabled = true;
    // Found 2026-11-02: the new version's window opened but this old one stayed, talking to nobody. When this
    // Leswi has gone, this window closes itself.
    const watch = setInterval(() => { act('ping').catch(() => { clearInterval(watch); closeOldWindow(); }); }, 1000);
  } catch (e) { toast('没有升级：' + e.message); checkUpgrade(); }
}
function closeOldWindow(said = '新版本已经在新窗口里打开了，这个旧窗口可以关掉。') {
  if (closeOldWindow.done) return;
  closeOldWindow.done = true;
  window.close();
  setTimeout(() => note(said), 1500);  // if the browser kept it open
}

// A member's change round stopped or failed halfway holds back every publish (user decision 2026-11-02). The user is
// never asked to judge the half-written code: 退回 restores the files, 接着做完 has Claude or Codex finish it (the publish still runs every test).
function showUnfinished(u) {
  const items = u.unfinished || [];
  const rows = items.map((it, i) => {
    const files = it.files.slice(0, 8).join('、') + (it.files.length > 8 ? ` 等 ${it.files.length} 个` : '') || '改动的文件没有记下';
    let tail;
    if (it.resuming) tail = '<p class="muted">正在接着做完，做完就不再挡着发布，无需再点“接着做完”。</p>'
      + (it.rollback ? `<div class="actions"><button class="ghost" data-undo="${i}">退回</button></div>` : '');
    else if (!it.here) tail = '<p class="muted">这是另一个空间里的改动，切到那个空间再处理。</p>';
    else tail = (!it.rollback && it.why ? `<p class="muted">${esc(it.why)}只能接着做完。</p>` : '')
      + '<div class="actions">' + (it.rollback ? `<button class="ghost" data-undo="${i}">退回</button>` : '')
      + `<button class="primary" data-resume="${i}">接着做完</button>`
      + `<button class="ghost" data-reviewed="${i}">已经做完并审过</button></div>`;
    return `<li><b data-i18n-skip>${esc(it.label)}</b>${it.at ? ' ' + esc(it.at) : ''} 改到一半停了：${esc(files)}${tail}</li>`;
  }).join('');
  dialog('<h2>有改到一半的改动，先不能发布</h2><p class="muted">成员动手时中途停下或出错，改过的文件还留在源码里，发布会把它们一起带进新版。'
    + '<br>“退回”：这些文件恢复成那次动手前的样子。<br>“接着做完”：叫 Claude 或 Codex 把它做完；发布时照常跑全套测试。'
    + '<br>“已经做完并审过”：它后来在普通聊天里做完了、另一个人也审过并说通过——写下审核人，就解除阻挡。</p>'
    + `<ul>${rows}</ul><div class="actions"><button class="ghost" data-close>先不管</button></div>`, close => {
      $('dialog').querySelectorAll('[data-undo]').forEach(b => b.onclick = async () => {
        const it = items[+b.dataset.undo];
        if (!await confirmBox('退回', `把 ${it.label} 这次改过的文件恢复成动手前的样子，这次改动就没有了。确定退回吗？`)) return showUnfinished(upgrade || u);
        try {
          const r = await act('unfinished_rollback', { build_id: it.build_id, space: it.space_id });
          note(`已退回 ${it.label} 改到一半的那次改动：恢复或删除了 ${r.count} 个文件。`);
          upgrade = r.upgrade || upgrade; renderUpgrade();
        } catch (e) { toast('没有退回：' + e.message); checkUpgrade(); }
      });
      $('dialog').querySelectorAll('[data-resume]').forEach(b => b.onclick = async () => {
        const it = items[+b.dataset.resume];
        close();
        try {
          const r = await act('unfinished_resume', { build_id: it.build_id, space: it.space_id });
          upgrade = r.upgrade || upgrade; renderUpgrade();
        } catch (e) { toast('没有安排：' + e.message); checkUpgrade(); }
      });
      // It was finished later in ordinary conversation and someone reviewed it: the user writes who, and it stops
      // holding back the publish. No name, no release: the record must never claim a review nobody did.
      $('dialog').querySelectorAll('[data-reviewed]').forEach(b => b.onclick = async () => {
        const it = items[+b.dataset.reviewed];
        const files = (it.files || []).slice(0, 4).join('、') || '（没记下文件）';
        const who = await ask('已经做完并审过', `这次改动后来是谁审过、说通过的？写成员的名字（或你自己的核对）。\n改动：${files}`, '');
        if (who === null) return;
        if (!who.trim()) { toast('没有解除：要写明是谁审过的。'); return; }
        try {
          const r = await act('unfinished_finished', { build_id: it.build_id, reviewer: who.trim(), space: it.space_id });
          note(`已解除：${r.label} 那次改动审核人是 ${r.reviewed_by}，发布不再被它挡着。`);
          upgrade = r.upgrade || upgrade; renderUpgrade();
        } catch (e) {
          toast('没有解除：' + e.message); checkUpgrade(); return;
        }
        if (upgrade && upgrade.unfinished && upgrade.unfinished.length) showUnfinished(upgrade); else close();
      });
    });
}

async function doPublish(u) {
  const space = S.space.id;
  if (blocksPublish(u)) return showBlocked(u);  // an unrecognized lock would otherwise just wait out the whole limit
  if (!await confirmBox('发布新版', `有 ${u.unreleased} 处改动还没发布，这次一起发。\n会先跑一遍测试（不含院子页面，约五分钟），全部通过才算准备好，到时再点“升级”换上。\n没通过的话，现在用的版本不受影响。`)) return;
  try {
    const r = await act('publish', { space });
    upgrade = r.upgrade || Object.assign({}, u, { queued: true }); renderUpgrade();
    note(`开始准备新版本：${r.changes} 处改动一起发布，好了会告诉你。`);
  } catch (e) { toast('没有发布：' + e.message); checkUpgrade(); }
}

function markBusy(member, busy, task) {
  const m = S.members.find(x => x.id === member);
  if (!m) return;
  const next = busy ? (task !== undefined ? task : m.task || '') : '';
  if (m.busy !== busy || m.task !== next) { m.busy = busy; m.task = next; renderSide(); }
}

// ----- window look: dark, light, or following the system (user 2026-11-23) -----------------------
const systemLight = matchMedia('(prefers-color-scheme: light)');
const forcedColors = matchMedia('(forced-colors: active)');
function syncWindowCaption() {
  if (!window.chrome?.webview) return;
  const colors = getComputedStyle(document.documentElement);
  window.chrome.webview.postMessage({
    type: 'leswi-caption', title: document.title, systemColors: forcedColors.matches,
    background: colors.getPropertyValue('--side').trim(), text: colors.getPropertyValue('--text-hi').trim()
  });
}
forcedColors.addEventListener('change', syncWindowCaption);
function applyTheme(pref) {
  pref = pref || document.documentElement.dataset.theme;
  document.documentElement.dataset.theme = pref === 'auto' ? (systemLight.matches ? 'light' : 'dark') : pref;
  syncWindowCaption();
}
systemLight.addEventListener('change', () => { if (attentionPrefs.theme === 'auto') applyTheme('auto'); });

// ----- attention while the user is elsewhere -----------------------------------------------------
let attentionPrefs = {sound: true, popup: true}, attentionTimer = null, attentionPopup = null;
const attentionPending = new Map(), attentionSeen = new Set(), attentionCompleted = new Map(), attentionStalls = new Map();
let attentionProgressReady = false;
function windowAway() { return document.hidden || !document.hasFocus(); }
function attentionPermission() {
  if (!('Notification' in window)) return S?.tray ? '桌面通知由 Windows 管理。' : '这个浏览器不支持系统通知。';
  if (window.chrome?.webview && Notification.permission !== 'granted')
    return '点“允许系统通知”后，回复提醒可显示成员头像。';
  return {granted: '已允许系统通知。', denied: '通知已被浏览器阻止，请在地址栏的网站权限中改为允许。',
    default: '还没授权：点“允许系统通知”，再在浏览器里点“允许”。'}[Notification.permission];
}
async function allowAttention() {
  if (!('Notification' in window)) return toast(attentionPermission());
  // This call must stay directly inside the user's click, before any network await.
  try { await Notification.requestPermission(); }
  catch (_) { toast('浏览器没有接受通知授权，请检查网站权限。'); }
  if ($('attentionPermission')) $('attentionPermission').textContent = attentionPermission();
  if (Notification.permission === 'granted') $('attentionInvite')?.remove();
}
function inviteAttention() {
  // 暂不 is remembered (user 2026-11-14: the invite came back on every refresh and could not be put away).
  if (S.life || S.tray || !attentionPrefs.popup || !('Notification' in window) || Notification.permission !== 'default' || $('attentionInvite')
    || localStorage.getItem('leswi-attention-later') === '1') return;
  const box = document.createElement('div'); box.id = 'attentionInvite'; box.className = 'msg note';
  box.innerHTML = '<p>你没在看窗口时，Leswi 可以用系统弹窗提醒你：成员回复了，或有事等你决定。</p><div class="row"><button class="ghost" id="allowAttention">允许系统通知</button><button class="ghost" id="laterAttention">暂不</button></div>';
  ProgressUI.route(box);
  $('allowAttention').onclick = allowAttention;
  $('laterAttention').onclick = () => { localStorage.setItem('leswi-attention-later', '1'); box.remove(); ProgressUI.fetchProgress(); };
}
function notifyAttention(text, key, avatar = null) {
  if (key && attentionSeen.has(key)) return;
  if (key) {
    attentionSeen.add(key);
    if (attentionSeen.size > 600) attentionSeen.delete(attentionSeen.values().next().value);
  }
  if (!windowAway()) return;
  attentionPending.set(key || text, {text, avatar});
  if (!attentionTimer) attentionTimer = setTimeout(flushAttention, 600);
}
async function flushAttention() {
  attentionTimer = null;
  const pending = [...attentionPending.values()];
  attentionPending.clear();
  if (!pending.length || !windowAway()) return;
  try {
    const reply = pending.findLast(item => item.avatar !== null);
    const title = reply?.text || 'Leswi 有新消息';
    const body = [...new Set(pending.map(item => item.text))].filter(text => text !== reply?.text).join('；').slice(0, 240);
    const translate = text => window.I18N ? I18N.t(text) : text;
    const notice = {title: translate(title), body: body || translate('打开 Leswi')};
    const webPopup = 'Notification' in window && Notification.permission === 'granted';
    // The native window uses the member's avatar after permission is granted. Until then, only flash.
    const result = await act('attention', {title: document.title, notice: webPopup || window.chrome?.webview ? undefined : notice});
    if (!webPopup || !result.away || result.native || !windowAway() || !attentionPrefs.popup || result.popup === false) return;
    if (attentionPopup) attentionPopup.close();
    attentionPopup = new Notification(notice.title, {body: notice.body, icon: new URL(reply?.avatar || 'icon.png', location.href).href,
      tag: 'leswi-attention', silent: result.sound === false});
    attentionPopup.onclick = () => { act('attention', {mode: 'focus', title: document.title}).catch(() => {}); window.focus(); attentionPopup?.close(); };
    attentionPopup.onerror = () => console.warn('系统通知未显示，请检查浏览器或 Windows 的通知权限。');
  } catch (e) { console.warn('提醒未完成：', e); }
}
function attentionEvent(kind, d) {
  // no system notice from a hidden companion area (space_news names its space by id, not scope)
  if (hiddenLife(d.scope) || (kind === 'space_news' && hiddenLife(d.id))) return;
  const who = d.label || (d.member ? label(d.member) : '成员');
  const scope = d.scope || '';
  const roundKey = d.execution ? `round:${scope}:${d.execution}` : '';
  if (kind === 'build_done' && roundKey) return; // The round will still emit its reply or terminal event.
  if (kind === 'reply' || kind === 'free' || kind === 'build_done') {
    const key = roundKey || (kind === 'reply' && d.id ? `reply:${scope}:${d.id}` : '');
    if (!key) {
      const fallback = `${scope}:${d.member || 'round'}`, now = Date.now();
      if (now - (attentionCompleted.get(fallback) || 0) < 2000) return;
      attentionCompleted.set(fallback, now);
    }
    if (kind === 'reply') notifyAttention(`${who} 回复了`, key, d.avatar || '');
    else notifyAttention(`${who}这一轮已结束`, key);
  } else if (['build_request', 'switch_request', 'slip_request', 'skill_request', 'call_held', 'call_stopped'].includes(kind)) {
    notifyAttention('有一张卡片等你决定', `card:${d.scope || ''}:${kind}:${d.id ?? d.member ?? Date.now()}`);
  } else if (kind === 'release_done') {
    notifyAttention(d.ok ? `新版本 ${d.version || ''} 已准备好` : '发布失败，请回到窗口查看原因');
  } else if (kind === 'error') {
    notifyAttention(`${who}${d.stopped ? '已停止' : '这次没能完成，请回来看看'}`, roundKey);
  } else if (kind === 'space_news') {
    notifyAttention(`${d.name}：${d.text}`, `news:${d.id}:${d.count}`);
  }
}
function observeAttentionProgress(data, scope = S?.space?.id || '') {
  for (const e of data?.executions || []) {
    const where = e.attention_scope ?? scope;
    const count = Number(e.metadata?.stalled?.['第几次'] || 0), key = `${where}:${e.id}`;
    const before = attentionStalls.get(key) || 0;
    attentionStalls.set(key, count);
    if (attentionProgressReady && !e.ended && count > 1 && count > before && !hiddenLife(where))
      notifyAttention(`${label(e.member)} 已卡住 ${count} 次，正在自动续做，是否停止由你决定`, `stall:${key}:${count}`);
  }
  attentionProgressReady = true;
  if (attentionStalls.size > 600) attentionStalls.delete(attentionStalls.keys().next().value);
}
function lookedBack() {
  if (windowAway()) return;
  clearTimeout(attentionTimer); attentionTimer = null; attentionPending.clear();
  attentionPopup?.close(); attentionPopup = null;
  act('attention', {mode: 'seen', title: document.title}).catch(() => {});
}
window.addEventListener('focus', lookedBack);
document.addEventListener('visibilitychange', lookedBack);
// Back to the window with the settings page open (e.g. after installing Node.js): look at the inbox again, redraw only when something changed.
window.addEventListener('focus', async () => {
  if (!onSettings()) return;
  const space = $('dialog').dataset.settingsSpace;
  if (space !== S.space.id) return;
  const seen = await lookInbox(space);
  if (seen.changed && onSettings() && space === S.space.id) openSettings(false, seen);
});

let eventStream = null, eventSeq = null;
function listen() {
  eventStream?.close();
  // A space snapshot advances the room's cursor, but cannot acknowledge the window's send failures.
  eventSeq ??= S.seq;
  const params = new URLSearchParams({t: TOKEN, since: S.seq, send_since: eventSeq, send_window: sendWindow});
  const es = eventStream = new EventSource(spacePath('/api/events?' + params));
  es.onmessage = e => {
    if (es !== eventStream) return;
    const item = JSON.parse(e.data);
    eventSeq = Math.max(eventSeq, item.seq);
    try { onEvent(item.kind, item.data); } catch (err) { console.error(err); }
  };
}

// ----- composer ----------------------------------------------------------------------------------
// Each tab keeps its own draft (user 2026-11-19: text typed in one tab followed her into the other).
let draftSeq = Date.now() * 1000, draftTimer = null, draftSpace = null, draftLane = '', draftRevision = 0, draftDirty = false;
let draftOpen = 0;
const draftCache = new Map();
const draftKey = (space, tab) => tab ? space + '\n' + tab : space;  // the same key as the server's
function nextDraftSeq() { draftSeq = Math.max(draftSeq + 1, Date.now() * 1000); return draftSeq; }
function saveDraft(beacon = false) {
  clearTimeout(draftTimer);
  if (!draftSpace || !draftDirty) return;
  const payload = {space: draftSpace, lane: draftLane, text: $('input').value, seq: nextDraftSeq()};
  draftCache.set(draftKey(draftSpace, draftLane), payload.text);
  if (beacon) {
    navigator.sendBeacon('/api/do/draft?t=' + encodeURIComponent(TOKEN), new Blob([JSON.stringify(payload)], {type: 'application/json'}));
  } else act('draft', payload).then(() => { draftFailures = 0; }).catch(e => {
    // Found 2026-11-02: during an upgrade's restart every keystroke said "草稿没有保存：Failed to fetch". Try again
    // quietly; say it only when it keeps failing and no upgrade is under way.
    draftFailures++;
    if (draftSpace === payload.space && draftLane === payload.lane) { draftDirty = true; draftTimer = setTimeout(() => saveDraft(), 3000); }
    if (draftFailures >= 3 && !(upgrade && upgrade.upgrading)) toast('草稿没有保存：' + e.message);
  });
}
let draftFailures = 0;
function editDraft() {
  draftRevision++; draftDirty = true;
  clearTimeout(draftTimer); draftTimer = setTimeout(() => saveDraft(), 400);
}
async function openDraft(space, tab = '') {
  draftOpen++;
  draftSpace = space; draftLane = tab; draftRevision++; draftDirty = false;
  const revision = draftRevision, key = draftKey(space, tab);
  $('input').value = draftCache.get(key) || ''; grow();
  try {
    const result = await act('draft', {space, lane: tab});
    draftSeq = Math.max(draftSeq, result.seq || 0);
    if (draftSpace === space && draftLane === tab && draftRevision === revision && !$('input').value) {
      $('input').value = result.text || ''; draftCache.set(key, $('input').value); grow();
    }
  } catch (e) { toast('草稿没有读回：' + e.message); }
}
function grow() { const t = $('input'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, innerHeight * .4) + 'px'; }
async function send() {
  const input = $('input');
  if (input.readOnly) return;
  const text = input.value.trim();
  if (!text && !pending.length) return;
  if (S.appearance) return renderGuideAppearance();
  if (S.creation && !S.creation.deferred) { if (!$('firstScreen').open) renderCreation(); return; }
  if (!S.members.length) return toast(S.life ? '没有可用的成员。' : '请先添加成员。');
  const project = S.life ? undefined : (currentProject() || {}).id;  // the tag: this message's project
  const ids = pending.map(p => p.id);
  const sentLane = S.life ? '' : lane;  // the tab it was sent from: it is said there, even if the user moves on
  const draft = {space: S.space.id, lane: sentLane, text: $('input').value, seq: nextDraftSeq()};
  clearTimeout(draftTimer); draftDirty = false; draftRevision++;
  draftCache.set(draftKey(draft.space, draft.lane), '');
  const requestId = crypto.randomUUID();
  const sent = pending;
  const el = messageEl({ text: text || '请看附件。', files: sent.map(p => ({ name: p.name, image: false })) });
  for (const p of sent.filter(p => p.preview)) {
    const img = document.createElement('img'); img.src = p.preview; img.alt = p.name; img.style.maxWidth = '200px';
    el.firstChild.prepend(img);
  }
  const entry = { el, space: S.space.id, draft, lane: sentLane, draftOpen, files: sent, retryKey: JSON.stringify([project, text, ids]) };
  $('firstChat')?.remove();  // the guide's greeting goes with the first line (greetAgain brings it back)
  sending.set(requestId, entry); add(el); renderDispatching(); toBottom();
  $('input').value = ''; grow(); previewSoon();
  pending = []; renderChips();
  // The line above the input box as the user saw it: this message goes by it, whatever the last one is changing.
  const talking_to = talkingNow()?.member || null;
  try {
    const r = await act('send', { lane: sentLane, text, attachments: ids, request_id: requestId, send_window: sendWindow, draft, project, talking_to });
    if (r.pick_discussion && sending.has(requestId)) {
      sending.delete(requestId); el.remove(); renderDispatching(); greetAgain(entry);
      if (restoreDraft(draft, sent)) pickDiscussion();
    }
  }
  catch (e) {  // refused before it started: nothing was recorded and the uploads are still there
    if (!sending.has(requestId)) return;
    entry.failed = true; entry.dispatching = false; renderDispatching(); greetAgain(entry);
    const back = restoreDraft(draft);
    el.firstElementChild.insertAdjacentHTML('beforeend', '<div class="error">这条消息没有发出去' + (back ? '，字已放回输入框' : '') + '：' + esc(e.message) + '</div>');
    showSendFailure(entry);
  }
}
// A failure that arrived while away is shown on the first visit back; keep only the editable draft after that.
function showSendFailure(entry) {
  if (!entry.el.isConnected || entry.space !== S.space.id || entry.lane !== lane) return;
  entry.failureShown = true;
  if (entry.files.length) {
    pending = entry.files.concat(pending);
    entry.files = [];
    renderChips();
  }
}
// The guide's greeting comes back when a line that took it did not go out: refused at once, turned into picking a
// discussion, or failed in the background before it was saved. Only while nothing in that chat went out or may still
// go out, so an earlier line failing never puts it back over a later one (Codex review 2026-11-28).
function greetAgain(entry) {
  if (!S.first_chat || entry.lane || $('firstChat') || S.space.id !== entry.space || lane !== entry.lane) return;
  const unsent = new Set([...sending.values()].filter(e => e.failed).map(e => e.el));
  if ([...sending.values()].some(e => e !== entry && !e.failed && e.space === entry.space && e.lane === entry.lane)) return;
  if ([...$('thread').querySelectorAll('.msg.user, .msg.ai')].some(m => !unsent.has(m))) return;
  showFirstChat(false);
  const first = [...sending.values()].find(e => e.failed && e.space === entry.space && e.lane === entry.lane && e.el.isConnected);
  if (first) first.el.before($('firstChat'));
}
// A send that failed before it was recorded gives its text back (found 2026-11-01: it was only shown under the message).
// Text typed since then is kept after it; in another space or tab the text waits in that one's saved draft.
function restoreDraft(draft, files = []) {
  if (draftSpace !== draft.space || draftLane !== (draft.lane || '')) {
    draftCache.delete(draftKey(draft.space, draft.lane));
    files.forEach(file => addAttachment(file, draft.space));
    return false;
  }
  const now = $('input').value;
  $('input').value = now ? draft.text + '\n' + now : draft.text; grow(); editDraft();
  if (files.length) { pending = files.concat(pending); renderChips(); }
  return true;
}
function showAttachments(home, previous = pendingHome) {
  if (pendingHome === home) return;
  if (previous && pending.length) pendingBySpace.set(previous, pending);
  pendingHome = home;
  pending = pendingBySpace.get(home) || (previous ? [] : pending);
  pendingBySpace.delete(home);
  renderChips();
}
function addAttachment(file, space) {
  if (S.space.id === space) { pending.push(file); renderChips(); }
  else pendingBySpace.set(space, [...(pendingBySpace.get(space) || []), file]);
}
async function upload(file, space = S.space.id, add = addAttachment, interjectionDraft) {
  try {
    const draft = interjectionDraft ? '&interjection_draft=' + encodeURIComponent(interjectionDraft) : '';
    const r = await fetch(spacePath('/api/upload?name=' + encodeURIComponent(file.name || 'file') + draft, space), { method: 'POST', headers: { 'X-Leswi-Token': TOKEN }, body: file });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error);
    if (data.kind === 'png' || data.kind === 'jpg') data.preview = URL.createObjectURL(file);
    add(data, space);
  } catch (e) { toast(`${file.name} 没加上：${e.message}`); }
}
function renderChips(box = $('chips'), items = pending, remove = i => { pending.splice(i, 1); renderChips(); }) {
  box.innerHTML = '';
  items.forEach((p, i) => {
    const el = document.createElement('div'); el.className = p.preview ? 'att att-image' : 'att';
    el.innerHTML = (p.preview
      ? `<button type="button" class="attachment-preview" title="放大图片"><img src="${esc(p.preview)}" alt="${esc(p.name)}"></button>`
      : `📄<span class="nm" title="${esc(p.name)}">${esc(p.name)}</span>`
        + `<span class="sz">${p.kind === 'file' && (p.chars || items === pending) ? p.chars + ' 字' : Math.max(1, Math.round(p.size / 1024)) + ' KB'}${p.kind === 'video' ? ' · 抽帧，无声音' : ''}</span>`)
      + '<button type="button" class="attachment-remove" title="移除" aria-label="移除">✕</button>';
    const preview = el.querySelector('.attachment-preview');
    if (preview) preview.onclick = () => Viewer.open(preview.firstElementChild);
    el.querySelector('.attachment-remove').onclick = () => remove(i);
    box.appendChild(el);
  });
}
function pastedName(file, i) { return file.name && file.name !== 'image.png' ? file.name : `粘贴的图片${i}.png`; }

// ----- spaces, project, history ------------------------------------------------------------------
// Space changes (switch, new, remove) can cross: a removal waits for a relay to stop. Four reviews on 2026-11-23 each
// found another order the page got wrong, so instead of reasoning per order: a late answer to an older change is not
// followed, nothing changes space while a removal is under way (the server refuses too), and once the last change
// is answered the page takes the server's whole state again.
// A rename is not a space change, but a state read from before it would put the old name back (Codex 2026-11-23):
// nameTurn moves when one starts and when it is answered, and a state read across either is read again.
let spaceTurn = 0, spacePending = 0, spaceSettled = 0, removingSpace = null, nameTurn = 0, namesPending = 0;
// Track which change is being read back, and which one the page has actually applied.
let spaceSyncing = null, spaceSynced = 0;
function spaceBlocked() {
  if (removingSpace) toast(`正在删除空间「${removingSpace}」，删完再换空间。`);
  return !!removingSpace;
}
// A removal only starts once the page shows where the server is (Codex 2026-11-23).
function spaceMoving() {
  if (!spacePending && spaceSynced === spaceTurn) return false;
  if (!spacePending && spaceSyncing !== spaceTurn) {
    toast('空间状态还没同步，正在重试。同步后请重新删除。');
    syncSpace();
  } else toast('正在换空间，换好再删除。');
  return true;
}
function spaceStart() { spacePending++; return ++spaceTurn; }
// Reminders held during the change: only one whose chat is not open and still has unread messages is shown.
// The state read only knows of reminders that came before it was asked for. One that came while it was on its way
// or while the chat loaded may be new, or may be an old one whose chat a quick switch already cleared, so the unread
// is read again until a read covers every held reminder (Codex reviews 2026-12-08).
// A reminder's own count is never trusted: one no read has covered yet stays held, the side keeps the last read counts,
// and it waits for a later read (Codex review 2026-12-08, fifth version).
// countedAt: the read count when a reminder last came straight through for a chat. A read asked before that
// does not know of it, so it leaves that chat's count alone (Codex review 2026-12-08, sixth version).
let stateReads = 0, heldRecheck = null;
const countedAt = new Map();
const heldAfter = read => [...heldBubbles.values()].some(b => b.read >= read);
// Only the counts: a rename crossing this read is the main read's business.
function takeUnread(fresh, asked) {
  let total = fresh.life_unread;
  for (const s of fresh.spaces) {
    const chat = S.spaces.find(x => x.id === s.id);
    if (!chat) continue;
    if ((countedAt.get(s.id) ?? 0) >= asked) total += (chat.unread || 0) - (s.unread || 0);
    else chat.unread = s.unread;
  }
  S.life_unread = total;
  renderSide();
}
// Answers the read the counts now cover, or null when another change began, also when a read failed meanwhile.
async function recountHeld(turn, read) {
  for (let tries = 0; tries < 3 && heldAfter(read); tries++) {
    const asked = ++stateReads;
    let fresh = null;
    try { fresh = await api('/api/state'); } catch (_) {}
    if (turn !== spaceTurn || spacePending) return null;
    if (!fresh) break;
    read = asked;
    takeUnread(fresh, asked);
  }
  return read;
}
function showHeldBubbles(turn, read) {
  // In the order they came, so the newest one still unread is the bubble left showing.
  for (const [life, {read: heldAt, seq, ...d}] of [...heldBubbles].sort((a, b) => a[1].seq - b[1].seq)) {
    if (heldAt >= read) continue;  // no read has covered it yet
    heldBubbles.delete(life);
    const chat = S.spaces.find(s => s.id === d.life);
    if (chat?.unread > 0) lifeBubble({...d, unread: chat.unread, unread_all: S.life_unread, held: seq});
  }
  if (heldBubbles.size) recheckHeld(turn);
}
// Reads again a little later; if the change is no longer the last one, the next state read takes the held reminders.
function recheckHeld(turn, tries = 0) {
  clearTimeout(heldRecheck);
  heldRecheck = setTimeout(async () => {
    if (turn !== spaceTurn || spacePending || spaceSynced !== turn || !heldBubbles.size) return;
    const asked = ++stateReads;
    let fresh = null;
    try { fresh = await api('/api/state'); } catch (_) {}
    if (turn !== spaceTurn || spacePending || spaceSynced !== turn) return;
    if (!fresh) { if (tries < 4) recheckHeld(turn, tries + 1); return; }
    takeUnread(fresh, asked);
    showHeldBubbles(turn, asked);
  }, 1000 * (tries + 1));
}
async function spaceDone() {
  spaceSettled++;
  if (!--spacePending) await syncSpace();
}
async function syncSpace() {
  const turn = spaceTurn;
  spaceSyncing = turn;
  try {
    let next, read;
    for (;;) {
      const names = nameTurn, opened = laneLocal, developer = devTurn;
      read = ++stateReads;
      next = await api(statePath());
      if (turn !== spaceTurn || spacePending) return;
      if (names === nameTurn && !namesPending && opened === laneLocal && developer === devTurn) break;
      if (namesPending) await new Promise(r => setTimeout(r, 100));
    }
    await showSpace(next);
    if (turn !== spaceTurn) return;
    read = await recountHeld(turn, read);
    // An older change finishing late, even by a failed read, must not mark the page as synced to itself.
    if (read === null || turn !== spaceTurn || spacePending) return;
    spaceSynced = turn;
    showHeldBubbles(turn, read);
  } catch (_) {
    // Keep deletion blocked until a later read is applied.
  } finally { if (spaceSyncing === turn) spaceSyncing = null; }
}
async function showSpace(next) {  // the server's state becomes the page's; the chat reloads unless it already is that space's
  const changed = S && S.space.id !== next.space.id;
  const devChanged = S && !!S.dev !== !!next.dev;
  // A whole-state read already in flight can carry the previous mode and its private speaker list.
  if (devChanged) devTurn++;
  // Developer mode on or off changes what the history may show (private drafts): an open list or search is read again
  // and pages still on their way in the old mode are dropped (Codex review 2026-12-10: drafts stayed on show).
  const shows = devChanged && !changed;
  if (shows) { histSeq++; histContext = false; }
  if (changed) {
    showAttachments(next.space.id, pendingHome ?? S.space.id);
    if (($('monthlyReview') || $('lifeImportCards') || $('embedDownload')) && !$('modal').hidden) $('dialog').querySelector('[data-close]')?.click();
    histSpaceTurn++;
    histNeedsRefresh = true;
    histContext = false;
    histOldest = null;
    $('histList').replaceChildren();
    $('histFound').textContent = '';
  }
  S = next; ProgressUI.setState(S); renderSide(); renderTop();
  window.VoiceUI?.show(S.space);
  renderLifeImportCards();
  // The greeting shown says what Leswi says now: a card enabled since turns "no companion yet" into "go to the life area"
  // without a reload of the chat (Codex review 2026-11-28).
  const greeting = $('firstChat');
  if (!changed && greeting && greeting.dataset.shows !== JSON.stringify(S.first_chat)) showFirstChat(false);
  if (changed && eventStream) listen();
  if (histNeedsRefresh && !spacePending) {
    // A switch reply can be shown early; wait for the last space action before reading its history.
    histNeedsRefresh = false;
    if (!$('drawer').hidden) loadHistory(true).catch(e => toast(e.message));
  }
  else if (shows && !$('drawer').hidden) loadHistory(true).catch(e => toast(e.message));
  if (laneSpace !== null && (laneSpace !== S.space.id || draftSpace !== S.space.id)) {
    saveDraft(); await Promise.all([openDraft(S.space.id), loadThread()]);
  }
  else if (threadNeedsRefresh && !spacePending) await loadThread();
}
async function switchSpace(id) {
  if (id === S.space.id || spaceBlocked()) return;
  const turn = spaceStart();
  let switched = false;
  try {
    saveDraft();
    // The final state read below also covers overlapping space actions and renames.
    await act('space', { do: 'switch', id, snapshot: false });
    switched = true;
  } catch (e) { toast(e.message); }
  finally { await spaceDone(); }
  if (!switched || turn !== spaceTurn || spaceSynced !== turn) return;
  document.querySelectorAll('.life-bubble').forEach(e => { if (e.dataset.life === id) e.remove(); });  // opened from the side
  if (S.appearance) renderGuideAppearance();
  if (S.space.life !== 'single') {
    const away = S.spaces.find(s => s.working);
    note(`已切换到空间「${S.space.name}」。这里的记忆和聊天记录与其他空间互不相通。` + (away ? `「${away.name}」那边还在继续做，做完左边会提示。` : ''));
  }
}
async function renameSpace(s) {  // from its row in the side list, or the pencil above the chat (the space open)
  const name = await ask('改名', `空间「${s.name}」的新名字：`, s.name);
  if (!name || name.trim() === s.name) return;
  nameTurn++; namesPending++;
  try {  // only names change: a space change still under way keeps deciding where the page is
    const r = await act('space', { do: 'rename', id: s.id, name }), named = new Map(r.spaces.map(x => [x.id, x.name]));
    S.spaces.forEach(x => { if (named.has(x.id)) x.name = named.get(x.id); });
    if (named.has(S.space.id)) S.space.name = named.get(S.space.id);
    renderSide(); renderTop();
  } catch (e) { toast(e.message); }
  finally { namesPending--; nameTurn++; }
}
async function removeSpace(s) {
  if (!s.life && s.id === S.space.id) return toast('先换到别的空间，再删除这个空间。');
  const message = [`删除「${s.name}」？`, '',
    '它的记忆和聊天记录会从列表里拿掉，不再打开。文件不会真的删掉，整个挪进数据文件夹里的 removed 文件夹，以后想找回可以找回来。'];
  if (s.life_type === 'single') message.splice(2, 0, '删除时会自动停用这位陪伴成员。');
  if (spaceBlocked() || spaceMoving() || !await confirmBox('删除空间', message)) return;
  // while the box was open: another removal, a switch or new space started, or the page moved onto this space
  if (spaceBlocked() || spaceMoving()) return;
  if (!s.life && s.id === S.space.id) return toast('先换到别的空间，再删除这个空间。');
  if (s.life && s.id === S.space.id) saveDraft();
  spaceStart();
  removingSpace = s.name;
  try { await act('space', { do: s.life ? 'remove_life' : 'remove', id: s.id }); note(`已删除空间「${s.name}」。`); }
  catch (e) { toast(e.message); }
  finally { removingSpace = null; await spaceDone(); }  // the list is read again there, after any rename meanwhile
}
async function loadHistory(reset) {
  if (histNeedsRefresh) {
    if (!spacePending && spaceSyncing !== spaceTurn) syncSpace();
    return;
  }
  const turn = histSpaceTurn, seq = ++histSeq;
  const files = histView === 'files';
  $('histFiles').setAttribute('aria-pressed', String(files));
  $('histSearch').parentElement.hidden = files;
  if (files) {
    const space = S.space.id, tab = laneSpace === space && !S.life ? lane : '';
    return FileCards.history(reset, space, tab, () => turn === histSpaceTurn && histView === 'files'
      && tab === (laneSpace === space && !S.life ? lane : ''));
  }
  if (histQuery && !histContext) return loadSearch();
  let items;
  try {
    if (histView === 'gallery') return await loadGalleryView();
    items = await api(spacePath('/api/messages?view=' + histView + '&limit=50' + (!reset && histOldest ? '&before=' + histOldest : '')));
  } catch (e) {
    if (turn === histSpaceTurn) toast(e.message);
    return;
  }
  if (turn !== histSpaceTurn || seq !== histSeq) return;
  $('histMore').hidden = false;
  if (reset) { $('histList').innerHTML = ''; histOldest = null; }
  const list = $('histList'), first = list.firstChild;
  for (const item of items) list.insertBefore(messageEl(item, true), first);
  if (items.length) histOldest = items[0].id;
  $('histMore').disabled = items.length < 50; $('histMore').textContent = items.length < 50 ? '没有更早的了' : '加载更早的';
  // the start of her single window still opens on the imported chat, however long the chat here has grown (review 12-03)
  // a search started or another page asked for meanwhile has the list now (review 12-03)
  if (items.length < 50 && histView === 'all' && !histQuery && S.life && S.space.life === 'single' && window.ImportedTranscript
      && !list.querySelector('.imported-transcript')) {
    const space = S.space.id, block = ImportedTranscript.element(space, await ImportedTranscript.load(space));
    if (turn !== histSpaceTurn || seq !== histSeq || histView !== 'all' || histQuery || space !== S.space.id) return;
    if (block && !list.querySelector('.imported-transcript')) list.insertBefore(block, list.firstChild);
  }
  if (reset) list.scrollTop = list.scrollHeight;
  if (!list.children.length) list.innerHTML = '<div class="older">这里还没有消息。</div>';
}

// History search (user 2026-11-17, "like Ctrl+F"): Leswi searches every message, not only the pages loaded here;
// a hit opens that message among its neighbours.
let histQuery = '', histContext = false, histTyping = null, histSeq = 0;
function markWords(root, q) {
  const low = q.toLowerCase(), walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), hits = [];
  for (let n; (n = walk.nextNode());) if (n.nodeValue.toLowerCase().includes(low)) hits.push(n);
  for (const n of hits) {
    const text = n.nodeValue, lower = text.toLowerCase(), frag = document.createDocumentFragment();
    let at = 0;
    for (let i; (i = lower.indexOf(low, at)) >= 0; at = i + low.length) {
      const m = document.createElement('mark'); m.textContent = text.slice(i, i + low.length);
      frag.append(text.slice(at, i), m);
    }
    frag.append(text.slice(at)); n.replaceWith(frag);
  }
}
function hitEl(item, q) {
  const el = document.createElement('button'), text = String(item.text).replace(/\s+/g, ' ');
  const start = Math.max(0, text.toLowerCase().indexOf(q.toLowerCase()) - 40);
  el.className = 'hit';
  el.innerHTML = `<span class="hit-who">${asWritten(item.label)} · ${esc(item.created)}${item.lane ? ` · 附栏「${esc(laneTitle(item.lane))}」` : ''}</span><span class="hit-text" data-i18n-skip>${esc((start ? '…' : '') + text.slice(start, start + 160) + (start + 160 < text.length ? '…' : ''))}</span>`;
  markWords(el.querySelector('.hit-text'), q);
  el.onclick = () => openFound(item.id, q);
  return el;
}
async function loadSearch() {
  const turn = histSpaceTurn;
  const seq = ++histSeq;  // a page of the plain list still on its way no longer lands in the results
  const q = histQuery, list = $('histList');
  $('histMore').hidden = true; $('histFound').textContent = '找…';
  let items;
  try { items = await api(spacePath('/api/messages?view=' + histView + '&q=' + encodeURIComponent(q))); }
  catch (e) {
    if (turn !== histSpaceTurn) return;
    $('histFound').textContent = '';
    return toast(e.message);
  }
  // moved, typed on, a hit was opened, or developer mode changed what may show meanwhile
  if (turn !== histSpaceTurn || seq !== histSeq || q !== histQuery || histContext) return;
  list.innerHTML = '';
  for (const item of items.slice().reverse()) list.appendChild(hitEl(item, q));  // newest on top
  $('histFound').textContent = !items.length ? '没找到' : items.length >= 200 ? '最新 200 条' : items.length + ' 条';
  list.scrollTop = 0;
}
async function openFound(id, q) {
  const turn = histSpaceTurn;
  const view = histView;  // the results were for this speaker; going back must keep it (review 2026-11-17)
  histContext = true; histView = 'all'; $('histView').value = 'all';  // the neighbours of every speaker
  $('histList').innerHTML = ''; histOldest = id + 16;  // a page ending a little after the hit, so what came next shows too
  await loadHistory(false);
  if (turn !== histSpaceTurn) return;
  $('histFound').innerHTML = '<button class="link-btn" id="histBack">回到结果</button>';
  $('histBack').onclick = () => { histContext = false; histView = view; $('histView').value = view; loadHistory(true); };
  const el = $('histList').querySelector(`[data-message-id="${id}"]`);
  if (!el) return;
  if (q) markWords(el, q);
  el.classList.add('found'); el.scrollIntoView({ block: 'center' });
}
function searchHistory(q) {
  histQuery = q.trim(); histContext = false;
  if (!histQuery) $('histFound').textContent = '';
  loadHistory(true);
}

// ----- dialogs -----------------------------------------------------------------------------------
// Resolves true once the page is in and wired, false when it was dropped. Everything a caller does to the page belongs
// in wire: while a panel is being told goodbye the page goes in later, so code after the call would find the old one.
let dialogTurn = 0;
let dialogCancel = null;  // answer no on a click beside the box; return false to keep it open
function dialog(html, wire) {
  const turn = ++dialogTurn;
  // A panel in the settings page is told goodbye before its frame goes with the page (GPT's review 2026-11-25):
  // replies stop, the instance closes, the teardown notice gets its second, and only then is anything replaced.
  if (panelView || panelGoing) {
    const shown = !$('modal').hidden, space = histSpaceTurn, asked = spaceTurn;
    // Stale by then (GPT's second review 2026-11-25): a newer page was asked for, the user closed the one this was
    // to redraw, or the space changed. It is dropped, never drawn and never reopening a closed window.
    // A space change counts from the moment it is asked for, not when its reply is shown (Codex 2026-11-25).
    return panelTeardown('closed').then(() =>
      turn !== dialogTurn || (shown && $('modal').hidden) || space !== histSpaceTurn || asked !== spaceTurn
        ? false : dialog(html, wire));
  }
  $('dialog').classList.remove('wide', 'settings');  // only the statistics page is wide; the settings page adds its own
  $('dialog').onscroll = null;  // the settings page sets its own
  $('dialog').innerHTML = html; $('modal').hidden = false; dialogCancel = null;
  const close = () => {
    $('modal').hidden = true;
    if (!panelView && !panelGoing) return void ($('dialog').innerHTML = '');
    panelTeardown('closed').then(() => { if ($('modal').hidden) $('dialog').innerHTML = ''; });
  };
  $('dialog').querySelectorAll('[data-close]').forEach(b => b.onclick = close);
  wire && wire(close);
  const first = $('dialog').querySelector('input'); first && first.focus({ preventScroll: true });  // a restored scroll position must stay (review 2026-11-17)
  return Promise.resolve(true);
}
function closeBeside(e) {  // closing beside a question answers it no, so nothing waits on it (Codex review 2026-11-28)
  if (e.target !== $('modal')) return;
  if (dialogCancel?.() === false) return;
  $('modal').hidden = true;
  dialogCancel = null;
}
function ask(title, text, value = '', password = false) {
  return new Promise(resolve => dialog(`<h2>${esc(title)}</h2><p class="muted">${esc(text)}</p>
    <div class="row"><input id="askValue" type="${password ? 'password' : 'text'}" value="${esc(value)}" style="flex:1"></div>
    <div class="actions"><button class="ghost" data-close>取消</button>
      <button class="primary" id="askOk">确定</button></div>`, close => {
      const ok = () => { const v = $('askValue').value; close(); resolve(v); };
      $('askOk').onclick = ok; $('askValue').onkeydown = e => { if (e.key === 'Enter') ok(); if (e.key === 'Escape') { close(); resolve(null); } };
      $('dialog').querySelector('[data-close]').onclick = () => { close(); resolve(null); };
      dialogCancel = () => resolve(null);
    }).then(shown => shown || resolve(null)));
}
function confirmBox(title, text, yes = '确定', no = '取消') {
  const body = Array.isArray(text) ? text.map(line => `<span>${esc(line)}</span>`).join('\n') : esc(text);
  return new Promise(resolve => dialog(`<h2>${esc(title)}</h2><p class="muted" style="white-space:pre-wrap">${body}</p>
    <div class="actions"><button class="ghost" data-close>${esc(no)}</button><button class="primary" id="yes">${esc(yes)}</button></div>`, close => {
      $('yes').onclick = () => { close(); resolve(true); };
      $('dialog').querySelector('[data-close]').onclick = () => { close(); resolve(false); };
      dialogCancel = () => resolve(false);
    }).then(shown => shown || resolve(false)));
}

let settingsTop = null;  // where the settings page was scrolled to, while it is open
let settingsTab = 'general';  // which group of the settings page is showing; kept until another is picked
let addonsTab = 'skills';  // skills, plugins or web services under 技能和插件; kept the same way

// ----- adding skills and plugins from outside (plan step 4) -----------------------------------------
// The inbox is looked at when the settings page is opened, when the window comes back to the front while it is open,
// and after a drop or a pasted address; a redraw after a tick reuses the last look.
let inboxCards = [];  // what the inbox holds that could not be installed, with Leswi's reason
const ARCHIVES = ['.zip', '.7z', '.rar', '.tar.gz', '.tgz'];
const onSettings = () => !$('modal').hidden && !!$('dialog').querySelector('[data-add-area]');
// A recognized package before it is installed (the user's picture, 11-17): a type tag per item, then what it does,
// What it may touch and what to watch out for, in Leswi's words (web_plugins._look).
const readyCard = (c, chat = false) => `<div class="review-item add-card" data-card="${esc(c.id)}">
    ${chat ? `<b>安装插件和技能</b><p class="muted">回复「你装」或点「装上」。技能会在所有工作空间启用，插件按共用设置生效。</p><p class="muted" data-i18n-skip>${esc(c.files.join('、'))}</p>`
      : `<div class="muted" data-i18n-skip>${esc(c.name)}</div>`}
    ${c.look.map(l => `<div class="add-look"><div><span class="add-tag">${esc(l.tag)}</span><b data-i18n-skip>${esc(l.name)}</b></div>
      <dl><dt>做什么</dt><dd class="clamp" data-clamp${l.does === '它没说' ? '' : ' data-i18n-skip'}>${esc(l.does)}</dd>
      <dt>要什么权限</dt><dd>${l.power.map(esc).join('<br>')}</dd>
      <dt>风险</dt><dd>${l.risk.length ? l.risk.map(esc).join('<br>') : '没看出来'}</dd></dl></div>`).join('')}
    <div class="row"><button class="primary" data-card-install="${esc(c.id)}">装上</button><button class="ghost" data-inbox-drop="${esc(c.id)}">不要了</button>
      ${chat ? '' : '<label><input type="checkbox" data-install-enable checked>安装后启用</label>'}</div></div>`;
function addonInstallCard(c) {
  const space = S.space.id, call = actionsIn(space);
  if ($('thread').querySelector(`[data-addon-install="${CSS.escape(c.id)}"]`)) return;
  const el = document.createElement('article');
  el.className = 'msg import-card'; el.dataset.addonInstall = c.id;
  el.innerHTML = readyCard(c, true);
  const buttons = [...el.querySelectorAll('button')];
  for (const button of buttons) button.onclick = async () => {
    for (const b of buttons) b.disabled = true;
    try {
      finishAddonInstall(space, await call('addon_install_answer', {id: c.id, approve: button.hasAttribute('data-card-install')}));
    } catch (e) {
      toast(e.message);
      for (const b of buttons) b.disabled = false;
    }
  };
  add(el, c.original);
}
function finishAddonInstall(space, d) {
  if (S?.space.id !== space) return;
  S.addon_install_cards = (S.addon_install_cards || []).filter(c => c.id !== d.id);
  addonCardRevision++;
  const row = $('thread').querySelector(`[data-addon-install="${CSS.escape(d.id)}"] .row`);
  if (row) row.textContent = d.approved ? '已安装并启用。' : '已取消安装。';
}
const addArea = () => `<div class="plus-panel" data-add-area>
    <label class="plus-drop"><input type="file" data-pick multiple hidden accept="${ARCHIVES.concat('.gz', '.md', '.png', '.json').join(',')}">
      <b>拖进来，或点这里选择</b><span class="muted">ZIP、7z 等压缩包、整个文件夹、SKILL.md 技能文件或角色卡（PNG、JSON）</span></label>
    <div class="muted">要装整个文件夹？<button class="link-btn" data-pick-folder>点这里选文件夹</button><input type="file" data-pick-dir webkitdirectory hidden></div>
    <div class="row"><input type="text" data-fetch-url placeholder="或贴链接：GitHub 仓库、里面的文件夹、Releases 页、压缩包链接" style="flex:1"><button class="primary" data-fetch>解析链接</button></div>
    <p class="muted">是技能还是插件，Leswi 自己认出来，先给你看它做什么、要什么权限；你点「装上」才装。</p>
    ${S.life ? '<p class="muted">在这里装的技能只在陪伴区可用。插件仍在共用列表管理。</p>' : ''}
    <div class="row"><button class="primary" data-web-add>接网上的服务</button><span class="muted">比如 PixelLab 画像素图；常用的点一下就填好，只要贴密钥。</span></div>
    ${inboxCards.filter(c => c.ready).map(c => readyCard(c)).join('')}
    ${inboxCards.filter(c => !c.ready).map(c => `<div class="review-item"><b class="muted" data-i18n-skip>${esc(c.name)}</b>${c.items ? `<span class="muted">（${esc(c.items)}）</span>` : ''}
        <div class="muted">没装上：${esc(c.say)}</div>
        <div class="row">${c.reason === 'need_node' ? '<a class="ghost" href="https://nodejs.org/zh-cn/download" target="_blank" rel="noopener">打开 Node.js 下载页</a>' : ''}
        <button class="ghost" data-inbox-ask="${esc(c.id)}">请成员看看</button>
        <button class="ghost" data-inbox-drop="${esc(c.id)}">${c.inbox ? '删掉' : '不要了'}</button></div></div>`).join('')}</div>`;
async function lookInbox(space) {
  try {
    const r = await act('plugin_inbox', { space });
    if (space !== S.space.id) return { changed: false, installed: [] };
    const changed = JSON.stringify(r.cards) !== JSON.stringify(inboxCards) || r.installed.length > 0;
    inboxCards = r.cards;
    return { changed, installed: r.installed };
  } catch (e) { toast(e.message); return { changed: false, installed: [] }; }
}
// Installs without a workspace scope choice still offer the space picker.
async function afterInstall(installed, spaces, space) {
  const act = actionsIn(space);
  if (!installed || !installed.length) return false;
  toast(installed.map(r => r.say).join('\n'));
  let items = installed.flatMap(r => [...r.skills.map(s => ({ ...s, action: 'skill_spaces', allSpaces: r.all_spaces })),
    ...(r.plugins || []).map(p => ({ ...p, action: 'plugin_spaces', allSpaces: r.all_spaces }))]);
  // the settings page then shows the group the new things went into
  if (items.length) addonsTab = items.some(i => i.action === 'skill_spaces') ? 'skills' : 'plugins';
  items = items.filter(i => !i.allSpaces);
  if (!items.length) return false;
  if (!spaces.length) { toast('新装的技能和插件，到工作空间的设置里勾哪些空间能用。'); return false; }
  await new Promise(resolve => dialog(`<h2>新装的给哪些空间用</h2><p class="muted">勾了的空间里成员才能用它；都不勾也行，以后在设置的技能、插件栏里还能改。${installed.every(r => r.ticked) ? '陪伴区里不用勾空间，一直能用。' : '勾哪个空间，和它本身要不要勾上是两回事：名字前面的勾还要你自己打。'}</p>
    ${items.map((s, i) => `<div class="review-item"><b data-i18n-skip>${esc(s.name)}</b>${s.action === 'plugin_spaces' ? '<span class="muted">（插件）</span>' : ''}<div class="row">${spaces.map(p => `<label data-i18n-skip><input type="checkbox" data-new-item="${i}" value="${esc(p.id)}"> ${esc(p.name)}</label>`).join(' ')}</div></div>`).join('')}
    <div class="actions"><button class="ghost" data-close>先不选</button><button class="primary" id="spacesOk">好</button></div>`, close => {
    const skip = $('dialog').querySelector('[data-close]'), ok = $('spacesOk');
    skip.onclick = () => { close(); resolve(); };
    // A confirmed answer stays in the queue until saved, even when the user clicks beside the box.
    dialogCancel = () => ok.disabled ? false : resolve();
    ok.onclick = async () => {
      ok.disabled = skip.disabled = true;
      const boxes = [...$('dialog').querySelectorAll('[data-new-item]')];
      boxes.forEach(b => { b.disabled = true; });
      for (const [i, s] of items.entries()) {
        const chosen = boxes.filter(b => b.dataset.newItem === String(i) && b.checked).map(b => b.value);
        if (chosen.length) { try { await act(s.action, { id: s.id, spaces: chosen }); } catch (e) { toast(e.message); } }
      }
      if ($('spacesOk') === ok) close();
      resolve();
    };
  }).then(shown => shown || resolve()));
  return true;
}
// A dropped folder is read level by level (webkitGetAsEntry); each file goes up at its path, then all of it into the inbox.
async function installDropped(entries, space) {
  const files = [];
  const walk = async (entry, path) => {
    if (entry.isFile) return files.push([await new Promise((ok, no) => entry.file(ok, no)), path + entry.name]);
    const reader = entry.createReader();
    for (let got; (got = await new Promise((ok, no) => reader.readEntries(ok, no))).length;)
      for (const child of got) await walk(child, path + entry.name + '/');
  };
  try { for (const entry of entries) await walk(entry, ''); } catch { return toast('有文件读不出来，没有装。'); }
  return installFiles(files, space);
}
// files: [File, path inside what was dropped or picked] -> uploaded as one batch and installed.
async function installFiles(files, space) {
  const act = actionsIn(space);
  if (!files.length) return toast('没收到文件。');
  let limits; try { limits = await act('plugin_limits'); } catch (e) { return toast(e.message); }
  if (files.length > limits.files || files.reduce((n, [f]) => n + f.size, 0) > limits.bytes) return toast(limits.say);
  const batch = crypto.randomUUID().replace(/-/g, '');
  toast('正在看是什么…');
  try {
    for (const [file, path] of files) {
      const r = await fetch(spacePath(`/api/plugins/upload?batch=${batch}&path=${encodeURIComponent(path)}`, space), { method: 'POST', headers: { 'X-Leswi-Token': TOKEN }, body: file });
      if (!r.ok) throw new Error((await r.json()).error);
    }
  } catch (e) { act('plugin_upload_done', { batch, keep: false }).catch(() => {}); return toast('没装上：' + e.message); }
  let r; try { r = await act('plugin_upload_done', { batch }); } catch (e) { return toast(e.message); }
  if (space !== S.space.id) return;
  inboxCards = r.cards;
  if (!r.installed.length && !r.cards.length) toast('没收到文件。');
  // what was just installed shows in its group, wherever the drop landed
  if (!onSettings() || settingsTab !== 'addons') { settingsTop = null; settingsTab = 'addons'; }
  openSettings(false, r);
}

// A service on the web with an MCP address (2026-11-19: one form for any of them): name, address, key; 连一下 shows
// what it offers, and only 装上 adds it. from: {name, url} when a pasted web page led here (url filled when Leswi
// knows that service's MCP address).
// Services Leswi knows sit on top as buttons (2026-11-19: a new user cannot know an MCP address); one fills the form
// and says where its key is copied from.
async function addWebService(from = null, space = S.space.id) {
  const act = actionsIn(space);
  from = from && from.name !== undefined ? from : null;  // a click event is not a prefill
  let known = [];
  try { known = (await act('plugin_web_known')).services; } catch { /* the form still works by hand */ }
  const keyHelp = s => s.key_page ? `到 <a href="${esc(s.key_page)}" target="_blank" rel="noopener">${asWritten(s.name)} <span>的账户页</span></a><span>，</span> 复制 API 密钥（API token / API key），贴进下面的「密钥」，再点「连一下」。`
    : `到 ${esc(s.name)} 的账户页复制 API 密钥，贴进下面的「密钥」，再点「连一下」。`;
  const lead = !from ? '' : from.url ? `<p>认出是 <b data-i18n-skip>${esc(from.name)}</b>，MCP 地址已经填好了。</p><p>${keyHelp(known.find(s => s.url === from.url) || from)}</p>`
    : '<p>你贴的是一个网页，不是安装包的下载地址。如果它是网上的服务，在它的文档里找 MCP 地址填进来。</p>';
  const picks = from ? '' : known.length ? `<h3>常用的服务</h3><div class="row">${known.map((s, i) => `<button class="ghost" data-web-known="${i}">${asWritten(s.name)}<span class="muted">（${esc(s.does)}）</span></button>`).join('')}</div>
    <p class="muted" id="webHelp">点一下就填好名字和地址，你只要贴密钥。不在这里的，在下面自己填。</p>` : '';
  dialog(`<h2>接网上的服务</h2>${lead}${picks}<p class="muted">只能接给了 MCP 地址的服务（一般写在那家的文档里，叫 MCP server、MCP 地址或 MCP endpoint）。只有普通 API、没有 MCP 地址的，这里接不上。</p>
    <div class="field web"><label>名字</label><input id="webName" placeholder="比如 PixelLab" maxlength="40" value="${esc(from ? from.name : '')}"></div>
    <div class="field web"><label>MCP 地址</label><input id="webUrl" placeholder="https://…" value="${esc(from ? from.url : '')}"></div>
    <div class="field web"><label>密钥</label><input id="webKey" type="password" autocomplete="off" placeholder="不要密钥的服务就空着"></div>
    <p class="muted">密钥只保存在这台电脑上并加密，只交给这个服务。</p>
    <label class="check"><input type="checkbox" id="webCosts" checked> 用它要花钱：成员只在你明说要用时才用，没说就先问你；在家和成员之间闲聊时不给它们用</label>
    <div id="webTools"></div>
    <div class="actions"><button class="ghost" data-close>取消</button><button class="ghost" id="webTry">连一下</button><button class="primary" id="webAdd" disabled>装上</button></div>`, close => {
    const form = () => ({ name: $('webName').value.trim(), url: $('webUrl').value.trim(), key: $('webKey').value.trim() });
    let tried = '';  // address and key as they were when 连一下 worked; changing either needs another try
    const sameAsTried = () => { const f = form(); return tried === JSON.stringify([f.url, f.key]); };
    const canAdd = () => { $('webAdd').disabled = !(sameAsTried() && form().name); };
    ['webName', 'webUrl', 'webKey'].forEach(id => $(id).oninput = canAdd);
    $('dialog').querySelectorAll('[data-web-known]').forEach(b => b.onclick = () => {
      const s = known[+b.dataset.webKnown];
      $('webName').value = s.name; $('webUrl').value = s.url; $('webHelp').innerHTML = keyHelp(s);
      $('webKey').focus(); canAdd();
    });
    $('dialog').querySelector('[data-close]').onclick = () => { close(); openSettings(); };
    $('webTry').onclick = async () => {
      const f = form();
      if (!f.url) return toast('先填 MCP 地址。');
      $('webTry').disabled = true; $('webTools').innerHTML = '<p class="muted">正在连…</p>';
      try {
        const r = await act('plugin_web_try', f);
        tried = JSON.stringify([f.url, f.key]);
        const c = r.check;
        const checked = !c ? '<p class="muted">它没有查余额这类不花钱的工具，密钥对不对，要等成员第一次用它时才知道。</p>'
          : c.ok ? `<p>用 <b data-i18n-skip>${esc(c.tool)}</b> 查了一次账户（不花钱），密钥能用：</p><div class="errors" data-i18n-skip>${esc(c.said)}</div>`
          : `<p>用 <b data-i18n-skip>${esc(c.tool)}</b> 查账户没成功，密钥可能不对或账户有问题：</p><div class="errors" data-i18n-skip>${esc(c.said)}</div>`;
        $('webTools').innerHTML = `${checked}<p>它能做这 ${r.tools.length} 样：</p><div class="errors" data-i18n-skip>${r.tools.map(t => `<b>${esc(t.name)}</b> ${esc(t.description)}`).join('<br>')}</div>
          <p class="muted">装上以后在插件栏里可以只留你想给成员用的几样。</p>`;
        canAdd();
        if (!f.name) toast('再起个名字就能装上。');
      } catch (e) { tried = ''; canAdd(); $('webTools').innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
      $('webTry').disabled = false;
    };
    $('webAdd').onclick = async () => {
      $('webAdd').disabled = true;
      let r; try { r = await act('plugin_web_add', { ...form(), costs: $('webCosts').checked, all_spaces: true }); } catch (e) { $('webAdd').disabled = false; return toast('没装上：' + e.message); }
      close(); inboxCards = r.cards; settingsTab = 'addons'; addonsTab = 'web'; settingsTop = null;
      openSettings(false, r);
    };
  });
}

const openToolLists = new Set();  // plugins whose tool list stays open while the page redraws after a tick

// The developer group of settings: stats and diagnostics (apart, so the English window check can draw it alone).
function devSection(info) {
  const pct = v => v === null || v === undefined ? '—' : Math.round(v * 100) + '%';
  return `<h3>模型版本</h3><p class="muted">每句回答记下了是哪个模型说的（只在这里显示，不告诉成员）。固定版本后不会自动升级；版本被停用时取消固定即可。</p>
        <table><tr><th>成员</th><th>现在的模型</th><th>用过的模型</th><th>固定版本</th><th></th></tr>`
      // a model name is the service's own word, kept as written: one called "第 3 次" is not an attempt (Codex 11-20)
      + info.versions.map(v => `<tr><td data-i18n-skip>${esc(v.label)}</td><td data-i18n-skip>${esc(v.current || '—')}</td>
          <td>${v.seen.map(s => `<span data-i18n-skip>${esc(s.model)}</span><span>（${s.replies} 句）</span>`).join('<br>') || '—'}</td>
          <td>${v.can_pin ? `<input data-pin="${esc(v.member)}" value="${esc(v.pinned)}" placeholder="不固定" list="pin-${esc(v.member)}" style="width:150px">
              <datalist id="pin-${esc(v.member)}">${v.seen.map(s => `<option value="${esc(s.model)}">`).join('')}</datalist>` : '—'}</td>
          <td>${v.can_pin ? `<button class="ghost" data-compare="${esc(v.member)}" data-current="${esc(v.pinned || v.current)}">新旧版本对比</button>` : ''}</td></tr>`).join('')
      + `</table><div class="row"><button class="ghost" id="savePins">保存固定版本</button></div>`
      + `<h3>每轮发给成员的内容</h3>` + info.fields.map(f => `<div class="field"><label>${esc(f.label)}</label>
        <input type="number" min="0" data-field="${f.key}" value="${f.value}"><span>${esc(f.hint)}</span></div>`).join('')
      + `<div class="row"><button class="ghost" id="saveFields">保存设置</button></div>
      <h3>每个成员的实际数据</h3><table><tr><th>成员</th><th>轮数</th><th>平均带聊天(条/字)</th><th>平均记忆字数</th><th>平均提示字数</th><th>聊天用时(秒)</th><th>改项目(次·平均)</th><th>画图(次·平均)</th><th>要取记忆</th><th>失败</th><th>你停掉的</th><th>撞上限</th></tr>`
      + info.stats.map(r => `<tr><td data-i18n-skip>${esc(r.label)}</td><td>${r.n}</td><td>${Math.round(r.recent_n)} / ${Math.round(r.recent_c)}</td><td>${Math.round(r.mem)}</td><td>${Math.round(r.prompt)}</td>
          <td>${r.chat_secs === null ? '—' : (+r.chat_secs).toFixed(1)}</td>
          <td>${r.build_n ? `${r.build_n} · <span>${(r.build_secs / 60).toFixed(1)} 分</span>` : '—'}</td><td>${r.draw_n ? `${r.draw_n} · <span>${Math.round(r.draw_secs)} 秒</span>` : '—'}</td><td>${pct(r.fetch_rate)}</td><td>${pct(r.fail_rate)}</td><td>${pct(r.stop_rate)}</td><td>${pct(r.limit_rate)}</td></tr>`).join('')
      + `</table><p class="muted">"失败"只算真的出错（断线、超时、额度、登录等）；你点了停止或退出 Leswi 打断的，算在"你停掉的"里。"撞上限"是想多翻记录却被上限挡住的轮数比例，偏高就该放宽。</p>
      <h3>断开与错误记录（最近 50 条）</h3><div class="errors">`
      // each piece its own text: the name stays as written, the error itself is looked up like any reason from the service
      + (info.errors.length ? info.errors.map(e => `${esc(e.created)}  <span data-i18n-skip>${esc(e.label)}</span>  <span>${esc(({ chat: '聊天', build: '动手', catchup: '补看' })[e.stage] || e.stage)}</span>  <span>第 ${e.attempt} 次</span>${e.retried ? '<span>，已自动重试</span>' : ''}\n<span>${esc(e.text.trim())}</span>`).join('\n\n') : '还没有出过错。') + '</div>'
      + `<h3>管家用的本地模型</h3><p class="muted"><span>管家在后台把聊天分成章节、判断是不是画图；书签由联网的成员来写。模型文件放进 models 文件夹就会出现在这里。</span>
          <span>现在用的：</span><span data-i18n-skip>${esc(info.caretaker.current.model || '—')}</span><span>（${info.caretaker.current.gpu ? '显卡' : 'CPU'}）</span></p>
        <div class="row"><select id="ctModel">${info.caretaker.models.map(m => `<option value="${esc(m.path)}" ${m.name === info.caretaker.current.model ? 'selected' : ''}>${esc(m.name)}（${m.mb} MB）</option>`).join('')}</select>
          <label><input type="checkbox" id="ctGpu" ${info.caretaker.current.gpu ? 'checked' : ''} ${info.caretaker.gpu_available ? '' : 'disabled'}> 用显卡</label>
          <button class="ghost" id="ctUse">换上</button></div>`
      + `<h3>误判记录（你说"我是让你画图 / 不是让你画 / 这不是纠正"的次数）</h3><div class="errors">`
      + (info.misjudges.length ? info.misjudges.map(m => `${esc(m.created)}  <span>${({ draw_missed: '该画图没画', draw_wrong: '不该画图却画了', correction_wrong: '不是纠正却算成纠正' })[m.kind] || esc(m.kind)}</span>\n<span data-i18n-skip>${esc(m.text)}</span>`).join('\n\n') : '还没有误判。') + '</div>'
      + (info.previous ? `<div class="row"><button class="ghost" id="versionBack">下次打开时退回 ${esc(info.previous)}</button></div>` : '');
}
function settingsInventory(inventory) {
  const groups = [['models', '模型'], ['tools', '工具'], ['skills', '技能'], ['plugins', '插件']];
  const row = (item, inFold) => `<div class="review-item"><b data-i18n-skip>${esc(item.name)}</b>${item.source && !inFold ? ` · ${asWritten(item.source)}` : ''} · <span>${esc(item.status)}</span>
      ${item.description ? `<div class="muted">${item.authored ? asWritten(item.description) : esc(item.description)}</div>` : '<div class="muted">暂无说明</div>'}
      ${item.reason ? `<div class="muted">${esc(item.reason)}</div>` : ''}</div>`;
  // Tools from one plugin fold under the plugin's name; built-in tools stay listed one by one.
  const tools = items => {
    const bySource = new Map();
    for (const item of items) if (item.source) bySource.set(item.source, [...(bySource.get(item.source) || []), item]);
    const folded = new Set();
    return items.map(item => {
      if (!item.source) return row(item, false);
      if (folded.has(item.source)) return '';
      folded.add(item.source);
      const list = bySource.get(item.source), usable = list.filter(t => t.status === '可用').length;
      return `<details class="fold inventory-fold"><summary>${asWritten(item.source)}<span> · ${list.length} 个工具，${usable} 个可用</span></summary>${list.map(t => row(t, true)).join('')}</details>`;
    }).join('');
  };
  return groups.map(([key, title]) => `<h3>${title}</h3><div data-inventory-group="${key}">${(key === 'tools' ? tools(inventory[key] || []) : (inventory[key] || []).map(item => row(item, false)).join('')) || '<p class="muted">暂无</p>'}</div>`).join('');
}

// ----- panel plugins (plan 2026-11-25, interface v4) ----------------------------------------------------
// A panel runs two frames deep: a sandbox proxy on another local port (another origin, no token), and inside it the
// panel's page with only allow-scripts. Only messages from that proxy frame and origin are read; a panel's own nested
// frames are not the proxy, so whatever they send is dropped. The list below is everything answered; the rest is refused.
let panelView = null;  // the one panel open: {id, space, instance, origin, frame, ...}
// a panel's name is its own words, but plugin.json may give an English one (panel.title_en); it follows the switch
const panelTitle = p => `<span data-i18n-skip data-panel-title="${esc(p.panel.title)}" data-panel-title-en="${esc(p.panel.title_en || p.panel.title)}">`
  + `${esc(window.I18N?.lang === 'en' && p.panel.title_en || p.panel.title)}</span>`;
const panelTitlesFollow = () => document.querySelectorAll('[data-panel-title]').forEach(el =>
  el.textContent = window.I18N?.lang === 'en' ? el.dataset.panelTitleEn : el.dataset.panelTitle);
const panelTheme = () => document.documentElement.dataset.theme;
let panelGoing = null;  // a teardown still waiting for the panel's answer: dialog() replaces nothing before it ends
function panelTeardown(reason) {
  const v = panelView;
  if (!v) return panelGoing || Promise.resolve();
  panelView = null; v.dead = true;  // from now on an answer still on its way is dropped
  clearInterval(v.watch);
  actionsIn(v.space)('panel_close', { instance: v.instance }).catch(() => {});
  const going = panelGoing = (async () => {
    if (reason && v.initialized && v.frame.isConnected) {  // ui/resource-teardown, waited for one second at most
      await new Promise(done => {
        v.torn = done; setTimeout(done, 1000);
        v.frame.contentWindow.postMessage({ jsonrpc: '2.0', id: 'teardown', method: 'ui/resource-teardown', params: { reason } }, v.origin);
      });
    }
    window.removeEventListener('message', v.listen);
    v.frame.remove();
  })().finally(() => { if (panelGoing === going) panelGoing = null; });
  return going;
}
async function panelMount(id, space, version) {
  await panelTeardown('closed');
  const box = $('dialog').querySelector(`[data-panel-box="${CSS.escape(id)}"]`);
  if (!box || box.closest('[hidden]')) return;
  let opened;
  try { opened = await actionsIn(space)('panel_open', { id }); } catch (e) { box.textContent = e.message; return; }
  if (opened.error) return openSettings();  // not granted any more (revoked, turned off, changed)
  if (!box.isConnected || box.closest('[hidden]') || panelView) return;
  const r = opened.result, frame = document.createElement('iframe');
  frame.className = 'panel-frame';
  frame.setAttribute('sandbox', 'allow-scripts allow-same-origin');  // the proxy's own; the panel inside gets less
  const v = panelView = { id, space, instance: r.instance, origin: r.origin, frame, initialized: false, sent: false };
  const reply = (rid, body) => !v.dead && frame.contentWindow.postMessage({ jsonrpc: '2.0', id: rid, ...body }, v.origin);
  const refuse = (rid, code, message, data) => reply(rid, { error: { code, message, ...(data ? { data } : {}) } });
  v.listen = e => {
    if (e.source !== frame.contentWindow || e.origin !== v.origin) return;
    const m = e.data;
    if (!m || typeof m !== 'object' || m.jsonrpc !== '2.0') return;
    if (v.dead) { if (m.id === 'teardown' && !m.method && v.torn) v.torn(); return; }
    const asks = 'id' in m && m.id !== null && m.id !== undefined;
    if (!m.method) return;  // the host sends no requests of its own while the panel is open
    switch (m.method) {
      case 'ui/notifications/sandbox-proxy-ready':
        if (v.sent) return;
        v.sent = true;
        return frame.contentWindow.postMessage({ jsonrpc: '2.0', method: 'ui/notifications/sandbox-resource-ready',
          params: { html: r.resource.text, sandbox: 'allow-scripts', csp: {}, permissions: {} } }, v.origin);
      case 'ui/notifications/sandbox-left':  // the panel's page is being replaced: it navigated by itself
        v.dead = true; panelView = null; clearInterval(v.watch);
        window.removeEventListener('message', v.listen); frame.remove();
        toast('面板试图离开本地，已经关掉并停用这个插件。');
        return actionsIn(space)('panel_left', { id, instance: v.instance }).catch(e => toast(e.message)).then(() => onSettings() && openSettings());
      case 'ui/initialize':
        if (!asks) return;
        return reply(m.id, { result: { protocolVersion: '2026-01-26', hostInfo: { name: 'Leswi', version: String(version || '') },
          hostCapabilities: { experimental: { 'leswi/usage': { version: 2, scope: r.scope, spans: r.spans } } },
          hostContext: { theme: panelTheme(), displayMode: 'inline', availableDisplayModes: ['inline'],
            containerDimensions: { width: box.clientWidth, maxHeight: Math.round(innerHeight * 0.8) },
            locale: window.I18N?.lang === 'en' ? 'en' : 'zh-CN', timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone, platform: 'desktop' } } });
      case 'ui/notifications/initialized':
        v.initialized = true; return;
      case 'ping':
        return asks && reply(m.id, { result: {} });
      case 'ui/notifications/size-changed': {
        const h = Number(m.params && m.params.height);
        if (h > 0) frame.style.height = Math.min(h, Math.round(innerHeight * 0.8)) + 'px';
        return;
      }
      case 'notifications/message':
        return;  // a panel's log lines are not shown to the user
      case 'leswi/usage/read':
        if (!asks) return;
        if (!v.initialized) return refuse(m.id, -32600, '还没握手');
        return actionsIn(space)('panel_usage', { id, instance: v.instance, span: m.params && m.params.span,
          target: m.params && m.params.target }).then(a => {
          if (v.dead || S.space.id !== space) return;  // closed or moved while it was read: dropped
          if (a.error && a.error.data && a.error.data.state === 'need_grant') {
            refuse(m.id, a.error.code, a.error.message, a.error.data);
            return panelTeardown('changed').then(() => onSettings() && openSettings());
          }
          reply(m.id, a.error ? { error: a.error } : { result: a.result });
        }, e => refuse(m.id, -32603, e.message));
    }
    if (asks) refuse(m.id, -32601, '首版面板不支持这个方法');
  };
  window.addEventListener('message', v.listen);
  v.watch = setInterval(() => {
    if (panelView !== v) return clearInterval(v.watch);
    if (S.space.id !== space) return panelTeardown('space-changed').then(() => onSettings() && openSettings());
    if (!frame.isConnected || box.closest('[hidden]') || $('modal').hidden) panelTeardown(frame.isConnected ? 'closed' : '');
  }, 400);
  frame.src = r.origin + '/sandbox.html';
  box.replaceChildren(frame);
}

const importFormats = allowCard => `<details class="import-formats"><summary>支持哪些格式</summary>
  <dl>
    <dt>Discord</dt><dd>在设置的「数据与隐私」申请数据包，解压后选择 messages.json 或 messages.csv。数据包只包含你发出的消息。</dd>
    <dt>Instagram</dt><dd>在账号中心导出 Instagram 的消息，格式请选 JSON。可选择 ZIP 或解压后的 message_1.json 等文件。HTML 格式暂不支持。</dd>
    <dt>Telegram</dt><dd>在电脑版的会话菜单选「导出聊天记录」，格式选 JSON，再选择 result.json。</dd>
    <dt>WhatsApp</dt><dd>在手机聊天菜单中选「导出聊天」，再选择导出的 TXT。</dd>
    <dt>ChatGPT</dt><dd>在设置的「数据控制」中导出数据，解压后选择 conversations.json 或分卷的聊天 JSON。</dd>
    <dt>Claude</dt><dd>在网页版或桌面版的「设置 → 隐私」中导出数据，解压后选择 conversations.json。</dd>
    <dt>Codex / Claude Code</dt><dd>在用户目录的 .codex/sessions 或 .claude/projects 中找到对应会话，选择该 JSONL 文件。</dd>
    <dt>微信 / QQ</dt><dd>在下方直接读取电脑版会话，也可选择兼容的聊天 JSONL。</dd>
    <dt>其他聊天</dt><dd>可选择逐行写成「发言人：内容」的 TXT，或包含 speaker、text 两列的 CSV。</dd>
    ${allowCard ? '<dt>角色卡</dt><dd>选择带有角色卡资料的 PNG 或 JSON。</dd>' : ''}
  </dl>
  <p class="muted">一次最多选择 6 份聊天导出文件。</p>
</details>`;

async function pickChatSources(request, options = {}) {
  const {files} = await request('chat_import_pick_files', options);
  return files;
}

function readOriginalFile(item) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(Error('读不到这份原著文件。'));
    reader.onload = () => resolve({name: item.name, data: reader.result.split(',')[1]});
    reader.readAsDataURL(item);
  });
}

function importWarnings(preview) {
  return preview?.warnings?.map(item => '<p class="muted" data-i18n-skip>' + esc(item.file) + ' · ' + esc(item.reason) + '</p>').join('') || '';
}

const missingImportTime = '这段记录的日期时间不全，整理时会按长度分段。';
let closingImportView;

// one span per sentence: the restart and resend lines come and go, and each one is translated on its own;
// a plain space between them so English sentences do not run together
function importUsageHtml(info) {
  const n = value => value.toLocaleString();
  return [
    info.restarted ? '<span>读法已更新，之前读到一半的进度用不上，这次从头读。</span>' : '',
    `<span>预计 ${n(info.requests)} 次请求，输入 ${n(info.chars)} 字，约 ${n(info.tokens_low)}–${n(info.tokens_high)} token。预计输出约 ${n(info.output_chars)} 字。</span>`,
    info.retry_requests > info.requests ? `<span>连接断开或长时间没有回应时会自动重发，最坏情况共 ${n(info.retry_requests)} 次请求。</span>` : '',
    '<span>实际用量以模型回执为准。</span>',
  ].filter(Boolean).join(' ');
}

function importDraftUsage(info) {
  const n = value => value.toLocaleString();
  return [
    info.restarted ? '读法已更新，之前读到一半的进度用不上，这次从头读。' : '',
    `预计最多 ${n(info.requests)} 次请求，输入约 ${n(info.chars)} 字（约 ${n(info.tokens_low)}–${n(info.tokens_high)} token），输出约 ${n(info.output_chars)} 字。`,
    info.retry_requests > info.requests ? `连接断开或长时间没有回应时会自动重发，最坏情况共 ${n(info.retry_requests)} 次请求。` : '',
    '实际用量以模型回执为准。',
  ].filter(Boolean).join('\n');
}

function confirmImportDraft(info, question) {
  const message = `${importDraftUsage(info)}\n${question}`;
  return window.confirm(window.I18N?.t(message) ?? message);
}

function draftReadingStatus(progress) {
  if (!progress) return '';
  const {done, total, state} = progress;
  if (state === 'running') return done < total ? `正在阅读第 ${done + 1} 批，共 ${total} 批` : '阅读完成，正在综合起草…';
  return done < total ? `未读完，已完成 ${done} / ${total} 批，可以继续阅读。` : '阅读完成，草稿未生成，可以重试起草。';
}

const personaPhotoStyles = {anime: '动画或漫画', game_cg: '游戏 CG', realistic: '真人写实'};

function worldBookRow(row = {}, disabled = false) {
  return `<div class="review-item" data-world-row>
    <label>标题 <input data-world-title maxlength="80" value="${esc(row.title || '')}" ${disabled ? 'disabled' : ''} data-i18n-skip></label>
    <label>触发词 <input data-world-keys value="${esc((row.keys || []).join('，'))}" placeholder="多个词用逗号隔开" ${disabled ? 'disabled' : ''} data-i18n-skip></label>
    <label>设定<textarea data-world-text class="import-input" rows="2" maxlength="800" ${disabled ? 'disabled' : ''} data-i18n-skip>${esc(row.text || '')}</textarea></label>
    <div class="row"><label><input type="checkbox" data-world-constant ${row.constant ? 'checked' : ''} ${disabled ? 'disabled' : ''}>每轮参考</label>
      <label><input type="checkbox" data-world-enabled ${row.enabled !== false ? 'checked' : ''} ${disabled ? 'disabled' : ''}>启用</label>
      <button type="button" class="ghost" data-world-remove ${disabled ? 'disabled' : ''}>移除</button></div>
    <details><summary>触发选项</summary>
      <label>优先级 <input type="number" data-world-order value="${esc(row.order ?? 100)}" ${disabled ? 'disabled' : ''}></label>
      <label>次要词 <input data-world-secondary value="${esc((row.secondary || []).join('，'))}" ${disabled ? 'disabled' : ''}></label>
      <label><input type="checkbox" data-world-selective ${row.selective !== false ? 'checked' : ''} ${disabled ? 'disabled' : ''}>使用次要词</label>
      <label>次要词匹配 <select data-world-logic ${disabled ? 'disabled' : ''}>${['任一匹配','不全匹配','全部不匹配','全部匹配'].map((name, i) => `<option value="${i}" ${(row.logic || 0) === i ? 'selected' : ''}>${name}</option>`).join('')}</select></label>
      <label>扫描消息条数 <input type="number" min="1" max="50" data-world-depth value="${esc(row.scanDepth ?? '')}" placeholder="默认 4 条" ${disabled ? 'disabled' : ''}></label>
      <label>触发概率 <input type="number" min="0" max="100" data-world-probability value="${esc(row.probability ?? 100)}" ${disabled ? 'disabled' : ''}>%</label>
      <label><input type="checkbox" data-world-case ${row.caseSensitive ? 'checked' : ''} ${disabled ? 'disabled' : ''}>区分大小写</label>
      <label><input type="checkbox" data-world-whole ${row.wholeWords ? 'checked' : ''} ${disabled ? 'disabled' : ''}>英文整词匹配</label>
    </details>
  </div>`;
}

function fictionPanel(fiction, disabled = false, imported = []) {
  const worldDisabled = disabled || !!fiction.world_error;
  const worldEntries = fiction.world_entries || fiction.world;
  return `<section class="review-item" data-fiction>
    <details><summary>世界书${worldEntries.length ? ` · ${worldEntries.length} 条` : ''}</summary>
      <p class="muted">聊到触发词时参考；留空时用标题匹配。正则可写 /表达式/flags。</p>
      ${fiction.world_error ? `<p class="warn" role="alert">${esc(fiction.world_error)} 修复原文件后可继续编辑。</p>` : ''}
      ${imported.length ? `<p>角色卡自带 ${imported.length} 条</p><ul>${imported.map(row => `<li data-i18n-skip>${esc(row.title)}</li>`).join('')}</ul>` : ''}
      <div data-world-list>${worldEntries.map(row => worldBookRow(row, worldDisabled)).join('')}</div>
      <div class="row"><button type="button" class="ghost" data-world-add ${worldDisabled ? 'disabled' : ''}>添加条目</button>
        <button type="button" class="ghost" data-world-save ${worldDisabled ? 'disabled' : ''}>保存世界书</button></div>
    </details>
    <label>${fiction.original ? '更换原著' : '上传原著'} <input type="file" data-fiction-file accept=".txt,.md" ${disabled ? 'disabled' : ''}></label>
    <p class="muted">支持一份 TXT 或 Markdown（最多 1 MB）。生成生平时选读片段，聊天时按话题参考。</p>
    ${fiction.original ? `<p>当前原著 <span data-i18n-skip>${esc(fiction.original)}</span></p>` : ''}
  </section>`;
}

function wireFiction(panel, save) {
  const fiction = panel.querySelector('[data-fiction]');
  if (!fiction) return;
  const list = fiction.querySelector('[data-world-list]');
  fiction.querySelector('[data-world-add]').onclick = () => {
    if (list.children.length >= 32) return toast('世界书最多可保存 32 条。');
    list.insertAdjacentHTML('beforeend', worldBookRow());
    list.lastElementChild.querySelector('[data-world-title]').focus();
  };
  list.onclick = e => e.target.closest('[data-world-remove]')?.closest('[data-world-row]').remove();
  fiction.querySelector('[data-world-save]').onclick = () => save({world: [...list.children].map(row => ({
    title: row.querySelector('[data-world-title]').value, text: row.querySelector('[data-world-text]').value,
    keys: row.querySelector('[data-world-keys]').value, constant: row.querySelector('[data-world-constant]').checked,
    enabled: row.querySelector('[data-world-enabled]').checked, order: row.querySelector('[data-world-order]').valueAsNumber,
    secondary: row.querySelector('[data-world-secondary]').value, selective: row.querySelector('[data-world-selective]').checked,
    logic: Number(row.querySelector('[data-world-logic]').value), scanDepth: row.querySelector('[data-world-depth]').valueAsNumber,
    probability: row.querySelector('[data-world-probability]').valueAsNumber,
    caseSensitive: row.querySelector('[data-world-case]').checked, wholeWords: row.querySelector('[data-world-whole]').checked,
  }))});
  fiction.querySelector('[data-fiction-file]').onchange = async e => {
    const file = e.target.files[0];
    if (!file) return;
    e.target.disabled = true;
    try {
      if (file.size > 1024 * 1024) throw Error('原著文本最多 1 MB。');
      await save({original: await readOriginalFile(file)});
    } catch (err) { toast(err.message); }
    finally { e.target.value = ''; e.target.disabled = false; }
  };
}

function openPersonaSources(id, name, fiction, showWorld = false) {
  return dialog(`<h2><span data-i18n-skip>${esc(name)}</span> 的世界书和原著</h2>${fictionPanel(fiction)}
    <div class="actions"><button type="button" class="ghost" id="fictionDone">完成</button></div>`, close => {
    const panel = $('dialog'), turn = dialogTurn;
    panel.querySelector('[data-fiction] details').open = showWorld;
    wireFiction(panel, async material => {
      const controls = [...panel.querySelectorAll('button, input, textarea')];
      controls.forEach(control => control.disabled = true);
      try {
        const updated = await act('persona_biography_material', {id, revision: fiction.revision, material});
        if (turn === dialogTurn && !$('modal').hidden) openPersonaSources(id, name, updated, !!material.world);
      } catch (err) { toast(err.message); }
      finally { controls.forEach(control => control.disabled = false); }
    });
    $('fictionDone').onclick = () => { close(); openSettings(); };
  });
}

function biographyFieldMax(profile, item, key) {
  return Math.max(profile.limits[key], item[key]?.length || 0);
}

function biographyPanel(profile) {
  const sections = {background: '底子', events: '大事件时间线', relationships: '关系表', memories: '原生记忆'};
  const sources = {canon: '原著', user: '用户设定', ai: 'AI 补写'};
  const timing = {before: ' · 起点前', after: ' · 起点后'};
  const fields = (item, key, label) => `<label>${label} <input data-biography-field="${key}" type="text" maxlength="${biographyFieldMax(profile, item, key)}"
    value="${esc(item[key])}" data-i18n-skip></label>`;
  return `<section data-biography><h3>角色生平</h3>
    <p class="muted">来源标记包括原著、用户设定和 AI 补写。待核对或不确定的内容先留在这里。</p>
    ${profile.entries.some(item => item.review) ? '<p role="status">前面的设定有改动，请核对标为「待核对」的条目。</p>' : ''}
    ${Object.entries(sections).map(([key, label]) => `<h4>${label}</h4>${profile.entries.filter(item => item.kind === key).map(item =>
      `<details class="review-item" data-biography-entry="${esc(item.id)}">
        <summary><span data-i18n-skip>${esc(item.title)}</span> · ${sources[item.source]}${timing[item.timing] || ''}
          ${item.uncertain ? ' · 不确定' : ''}${item.locked ? ' · 已锁定' : ''}${item.review ? ' · 待核对' : ''}</summary>
        <p data-i18n-skip>${esc(item.text)}</p>
        ${key === 'events' ? `<p>时间 <span data-i18n-skip>${esc(item.start)}</span> · 在场 <span data-i18n-skip>${esc(item.people)}</span>
          · 影响 <span data-i18n-skip>${esc(item.impact)}</span></p>` : ''}
        ${item.reference ? `<p>来源 <span data-i18n-skip>${esc(item.reference)}</span></p>` : ''}
        ${item.citation ? `<p>原文依据 <span data-i18n-skip>${esc(item.citation.file)} · ${esc(item.citation.chapter)}</span></p>
          <blockquote style="white-space:pre-wrap" data-i18n-skip>${esc(item.citation.quote)}</blockquote>` : ''}
        ${fields(item, 'title', '标题')}
        <label>内容<textarea data-biography-field="text" class="import-input" rows="2" maxlength="${biographyFieldMax(profile, item, 'text')}" data-i18n-skip>${esc(item.text)}</textarea></label>
        ${key === 'events' ? fields(item, 'start', '时间') + fields(item, 'people', '在场人') + fields(item, 'impact', '影响') : ''}
        ${fields(item, 'reference', '来源说明')}
        <div class="row"><label><input type="checkbox" data-biography-uncertain ${item.uncertain ? 'checked' : ''}>不确定</label>
          <button type="button" class="ghost" data-biography-save>保存条目</button></div>
      </details>`).join('')}`).join('')}
  </section>`;
}

function wireBiography(panel, profile, save) {
  for (const button of panel.querySelectorAll('[data-biography-save]')) button.onclick = () => {
    const row = button.closest('[data-biography-entry]');
    save({entry: row.dataset.biographyEntry, revision: profile.revision, uncertain: row.querySelector('[data-biography-uncertain]').checked,
      ...Object.fromEntries([...row.querySelectorAll('[data-biography-field]')].map(field => [field.dataset.biographyField, field.value]))});
  };
}

function openPersonaBiography(id, name, profile) {
  return dialog(`<h2><span data-i18n-skip>${esc(name)}</span> 的生平</h2>${profile ? biographyPanel(profile) : ''}
    <div class="actions"><button class="ghost" id="biographyRedraft">${profile ? '重新生成' : '生成生平'}</button><button class="ghost" id="biographyDone">完成</button></div>`, close => {
    const panel = $('dialog');
    const turn = dialogTurn;
    const perform = async action => {
      const controls = [...panel.querySelectorAll('button:not(:disabled)')];
      controls.forEach(button => button.disabled = true);
      try {
        const updated = await action();
        if (updated && turn === dialogTurn && !$('modal').hidden) await openPersonaBiography(id, name, updated);
      } catch (e) { toast(e.message); }
      finally { controls.forEach(button => button.disabled = false); }
    };
    if (profile) wireBiography(panel, profile, body => perform(() => act('persona_biography_edit', {id, ...body})));
    $('biographyRedraft').onclick = () => perform(async () => {
      const estimate = await act('persona_biography_estimate', {id});
      if (!confirmImportDraft(estimate, '重新生成生平会保留已锁定的条目。确认继续？')) return;
      return act('persona_biography_redraft', {id, confirmation: estimate.confirmation});
    });
    $('biographyDone').onclick = () => { close(); openSettings(); };
  });
}

function importDirectControls(offer, query, showBoth, blocked) {
  return `<div class="review-item" id="importWechatBox">
      <b>直接从微信或 QQ 导</b>
      <p class="muted">请先打开电脑版微信或 QQ。读取后可以搜索群聊和私聊，勾选要预览的会话。</p>
      <div class="import-direct-controls"><input id="importWho" type="text" maxlength="80" placeholder="搜索会话名称" aria-label="搜索会话名称"
        value="${esc(query ?? offer?.who ?? '')}" ${blocked ? 'disabled' : ''}>
        ${showBoth || offer?.platform !== 'qq' ? `<button class="ghost" id="importWechat" ${blocked ? 'disabled' : ''}>从微信读取</button>` : ''}
        ${showBoth || offer?.platform !== 'wechat' ? `<button class="ghost" id="importQQ" ${blocked ? 'disabled' : ''}>从 QQ 读取</button>` : ''}
      </div></div>`;
}

function importDirectCatalog(catalog, selection, blocked) {
  return catalog ? `<section class="review-item" id="importDirectCatalog">
      <h3>${catalog.platform === 'qq' ? 'QQ 会话' : '微信会话'}</h3>
      <p class="muted">每批最多勾选 30 个会话。</p>
      <div style="max-height:18rem;overflow:auto">
        ${catalog.chats.map(item => `<label class="review-item" style="display:block;overflow-wrap:anywhere"
          data-direct-match="${esc(`${item.title} ${item.match || ''} ${item.id}`)}">
          <input type="checkbox" data-direct-pick="${esc(item.id)}" ${selection.has(item.id) ? 'checked' : ''} ${blocked ? 'disabled' : ''}>
          <b data-i18n-skip>${esc(item.title)}</b><br>
          <span>${item.group ? '群聊' : '私聊'}</span> · <span>${item.count}</span> <span>条记录</span>
          ${item.last ? ` · <time data-i18n-skip>${esc(new Date(item.last * 1000).toLocaleString())}</time>` : ''}
        </label>`).join('')}
      </div>
      <p class="muted" id="importDirectEmpty" hidden>没有匹配的会话。</p>
      <div class="actions">
        <button class="ghost" id="importDirectBack" ${blocked ? 'disabled' : ''}>返回导入</button>
        <button class="primary" id="importDirectPreview" disabled>预览所选会话</button>
      </div>
    </section>` : '';
}

function wireImportDirect(root, selection, blocked, onQuery, onPicks) {
  const input = root.querySelector('#importWho');
  if (!input) return;
  const catalog = root.querySelector('#importDirectCatalog');
  const rows = [...root.querySelectorAll('[data-direct-match]')];
  const filter = () => {
    const query = input.value.trim().toLocaleLowerCase();
    for (const row of rows) row.hidden = !row.dataset.directMatch.toLocaleLowerCase().includes(query);
    catalog.querySelector('#importDirectEmpty').hidden = rows.some(row => !row.hidden);
  };
  input.oninput = () => { onQuery(input.value); if (catalog) filter(); };
  if (!catalog) return;
  const preview = catalog.querySelector('#importDirectPreview');
  const sync = () => { preview.disabled = blocked || !selection.size || selection.size > 30; };
  catalog.onchange = ({target}) => {
    const id = target.dataset.directPick;
    if (target.checked && selection.size >= 30) {
      target.checked = false;
      return;
    }
    if (target.checked) selection.add(id);
    else selection.delete(id);
    onPicks?.([...selection]);
    sync();
  };
  sync();
  filter();
}

// Imported while her window was open: the chat in the middle and the history drawer show it at once (review 12-03).
async function importFinished(space) {
  await refresh();
  if (space !== S.space.id || spaceMoving()) return;
  await loadThread();
  if (space === S.space.id && !$('drawer').hidden) await loadHistory(true);
}
async function openImportAssistant(space, kind, onReady = () => importFinished(space), guide = {}) {
  const call = (name, data = {}, keepalive = false) => api('/api/do/import_assistant_' + name,
    {space, kind, id: stage?.id, ...guide, ...data}, keepalive);
  await closingImportView;
  let stage;
  stage = await call('open');
  let {message = '', description = '', owners = {}, roles = {}, card = '', direct_query: directQuery = null} = stage.view || {};
  let selection = new Map(Object.entries(stage.view?.selection || {}));
  const directSelection = new Set(stage.view?.direct_picks || []);
  let error = '', viewSeq = stage.view_seq || 0, viewSave;
  if (!stage.cards.some(item => item.id === card)) card = stage.draft_card || '';

  function render() {
    const running = stage.state === 'running', waiting = stage.state === 'waiting', done = stage.state === 'done';
    const {result, members, cards, direct_catalog: directCatalog} = stage;
    const conversations = directCatalog ? [] : stage.conversations;
    const makeProfile = kind === 'life', helper = stage.helper, chatting = stage.mode === 'chat';
    const worldWarnings = cards.find(item => item.id === card)?.world_warnings || [];
    const directBox = (!chatting || stage.direct || directCatalog) ?
      importDirectControls(stage.direct, directQuery, !chatting, running || waiting) : '';
    const catalogBox = importDirectCatalog(directCatalog, directSelection, running || waiting);
    const selected = item => selection.get(item.id) ?? (stage.direct_preview ||
      !stage.from_find && (item.suggested || conversations.length === 1));
    const keys = () => conversations.filter(selected).map(item => item.id);
    const pickedRoles = item => ({...item.profile_roles, ...roles[item.id]});
    const missingSpeaker = () => makeProfile && conversations.filter(selected).some(item => {
      const {speaker, user} = pickedRoles(item);
      return speaker ? speaker === user : !item.only_user;
    });
    const roleOptions = (item, value) => item.speakers.map(name =>
      `<option data-i18n-skip value="${esc(name)}" ${name === value ? 'selected' : ''}>${esc(name)}</option>`).join('');
    const peopleFields = item => {
      const {speaker, user} = pickedRoles(item);
      const ownerSelect = `<select data-profile-speaker="${esc(item.id)}" ${running ? 'disabled' : ''}>
        <option value="">${item.only_user ? '只保留原话' : '请选择'}</option>${roleOptions(item, speaker)}</select>`;
      const userSelect = `<select data-profile-user="${esc(item.id)}" ${running ? 'disabled' : ''}>
        <option value="">未指定</option>${roleOptions(item, user)}</select>`;
      return `<div class="row"><label>哪位发言人对应原主 ${ownerSelect}</label><label>哪位是你 ${userSelect}</label></div>`;
    };
    const savedView = () => {
      viewSeq = Math.max(viewSeq + 1, Date.now() * 1000);
      return {message, description, selection: Object.fromEntries(selection), owners, roles, card,
        draft_card: stage.draft_card, direct_query: directQuery, direct_picks: [...directSelection], seq: viewSeq};
    };
    const turn = (text, mine) => `<div class="import-turn ${mine ? 'mine' : ''}"><strong>${mine ? '你' : 'AI'}</strong>
      <p data-i18n-skip>${esc(text)}</p></div>`;
    const dialogue = stage.dialogue.map(line => turn(line.text, line.role === 'user')).join('');
    const composer = helper ? `<textarea id="importIntent" class="import-input" rows="2" maxlength="2000"
      aria-label="想导入什么" ${running || waiting ? 'disabled' : ''}>${esc(message)}</textarea>
      <button class="ghost" id="importAsk" ${running || waiting || !message.trim() ? 'disabled' : ''}>发送</button>` :
      '<p class="muted">还没有连接成功的成员。可以手动导入，或连上成员后回来继续。</p>';
    const readingStatus = stage.draft_progress ?
      `<p class="muted" role="status" id="importDraftProgress">${draftReadingStatus(stage.draft_progress)}</p>` : '';
    const reply = (!chatting || running || stage.state === 'failed' || stage.reply &&
      !stage.dialogue.some(line => line.text === stage.reply)) ? `<p class="muted" data-i18n-skip>${esc(stage.reply)}</p>` : '';
    return dialog(`<div id="importAssistant">
      <header class="import-heading"><h2 id="importHeading">${done ? '导入完成' : chatting ? 'AI 导入帮手' : '导入以前的资料'}</h2>
        <button type="button" class="ghost import-close" id="importClose" aria-label="关闭">×</button></header>
      ${done ? `<p>已导入 ${esc(result.saved)} 段，已有 ${esc(result.existing)} 段。</p>
        ${result.media_capacity_notice ? `<p role="status" data-i18n-skip>${esc(result.media_capacity_notice)}</p>` : ''}
        ${result.media_source_notice ? `<p role="status" data-i18n-skip>${esc(result.media_source_notice)}</p>` : ''}
        ${result.profile ? '<p>已保存原主档案。可在设置的「技能和插件 → 插件 → 导入聊天记录」里查看、修改，或确认用量后起草互动方式。</p>' : ''}
        ${result.profile_kept === 'window' ? '<p>这段聊天以前导入过。窗口里的发言人已按这次的选择更正，原主档案仍沿用第一次的选择。</p>' : ''}
        ${result.profile_kept === 'none' ? '<p>这段聊天以前导入过，这次选的发言人没有用上：窗口开头放的是更新的那段聊天，原主档案也还按第一次的选择，没有重做。</p>' : ''}
        ${result.companion ? '<p>角色卡已保存并启用。</p>' : ''}
        ${result.reference_saved ? '<p>参考图已存为陪伴成员的原始照片。</p>' : ''}` : `
      <div class="import-modes">
        <button class="ghost" id="importManual" ${running || !chatting ? 'disabled' : ''}>我自己导</button>
        <button class="ghost" id="importChat" ${running || chatting ? 'disabled' : ''}>跟 AI 说</button></div>
      ${chatting ? `
        ${dialogue ? `<div class="import-dialogue" role="log" aria-label="导入对话">${dialogue}</div>` :
          '<p class="muted">告诉 AI 你想导入哪段聊天，比如「帮我找微信里和小林的聊天记录」。</p>'}
        ${directBox}
        ${stage.search ? `<section class="review-item" id="importSearch">
          <b>允许搜索以下文件夹吗？</b><ul>${stage.search.folders.map(path => `<li data-i18n-skip>${esc(path)}</li>`).join('')}</ul>
          <p class="muted">会在这些文件夹内查找聊天导出文件。</p>
          <div class="row"><button class="primary" id="importFind">同意搜索</button>
            <button class="ghost" id="importSearchFolder">选择其他文件夹</button>
            <button class="ghost" id="importDecline">暂不搜索</button></div></section>` : ''}
        ${composer}` : `
        <section class="review-item">
          <div class="import-format-line"><span class="muted">Discord、Instagram、Telegram、WhatsApp 等</span>${importFormats(true)}</div>
          <button id="importFiles" class="ghost" ${running ? 'disabled' : ''}>选择聊天或角色卡</button>
        </section>${directBox}`}
      ${reply}
      ${importWarnings(stage)}
      ${stage.can_identify && helper ? `<button class="ghost" id="importIdentify" ${running ? 'disabled' : ''}>让 AI 辨认格式</button>` : ''}
      ${catalogBox}
      ${!directCatalog && stage.total > conversations.length ? '<p class="muted">先显示部分聊天。可以告诉我聊天对象、时间或聊过的内容。</p>' : ''}
      ${conversations.map(item => `<div class="review-item">
        <label><input type="checkbox" data-import-pick="${item.id}" ${selected(item) ? 'checked' : ''} ${running ? 'disabled' : ''}>
          <b data-i18n-skip>${esc(item.title)}</b></label>
        <p><span>${item.source === 'generic' ? '其他聊天' : esc(item.source)}</span>
          <span data-i18n-skip>· ${esc([item.speakers.join('、'), item.time_span.join(' — '), item.file].filter(Boolean).join(' · '))}</span></p>
        <details><summary>看几句原话</summary>${item.sample.map(line => `<p data-i18n-skip><b>${esc(line.speaker)}</b> ${esc(line.text)}
          ${(line.media_status || []).map(file => `<span class="muted"> · ${esc(file.name)}（${file.available ? '有原件' : '缺少原件'}）</span>`).join('')}</p>`).join('')}</details>
        ${makeProfile ? peopleFields(item) : ''}
        <div class="row"><span>归属</span>${item.owner ? asWritten(members[item.owner]) :
          `<select aria-label="归属" data-import-owner="${item.id}" ${running ? 'disabled' : ''}><option value="">请选择</option>
            ${Object.entries(members).map(([id, name]) => `<option value="${esc(id)}" data-i18n-skip ${owners[item.id] === id ? 'selected' : ''}>${esc(name)}</option>`).join('')}</select>`}
          <span>${item.messages} 条原话</span></div></div>`).join('')}
      ${worldWarnings.length ? `<details open class="review-item"><summary>世界书导入差异</summary><ul>${worldWarnings.map(note => `<li>${esc(note)}</li>`).join('')}</ul></details>` : ''}
      ${!directCatalog && (conversations.length || cards.length) ? `
        <label for="importDescription">角色卡补充说明</label>
        <textarea id="importDescription" class="import-input" rows="2" maxlength="2000"
          placeholder="写下想补充的性格、说话方式或相处习惯" ${running ? 'disabled' : ''}>${esc(description)}</textarea>
        <button class="ghost" id="importDraft">${stage.draft_progress?.state === 'paused' ? '继续分析并起草角色卡' : '分析并起草角色卡'}</button>
        ${readingStatus}
        ${helper ? '' : '<p class="muted">连接成员后可分析角色卡。</p>'}` : ''}
      ${cards.map(item => `<div class="review-item">
        <label><input type="radio" name="import-card" value="${item.id}" ${card === item.id ? 'checked' : ''} ${running ? 'disabled' : ''}>
          <b data-i18n-skip>${esc(item.name)}</b></label>
        <details ${cards.length === 1 || card === item.id ? 'open' : ''}><summary>看角色卡</summary>
          ${item.picture ? `<img class="avatar" alt="" src="data:image/png;base64,${esc(item.picture)}">` : ''}
          ${item.appearance ? `<p class="muted"><span>照片画风</span> · <span>${personaPhotoStyles[item.appearance.style] || ''}</span>${item.appearance.source_work ? ` · <span data-i18n-skip>${esc(item.appearance.source_work)}</span>` : ''}</p>` : ''}
          <p style="white-space:pre-wrap;overflow-wrap:anywhere" data-i18n-skip>${esc(item.text)}</p></details></div>`).join('')}
      ${cards.length && kind === 'work' && conversations.length ? '<label><input type="radio" name="import-card" value=""> 本次只导入聊天</label>' : ''}
      `}
      <p role="status" class="muted" id="importError" data-i18n-skip>${esc(error)}</p>
      <div class="actions">${done ? '<button class="primary" id="importNext">下一步</button>' : `
        <button class="ghost" id="importSkip">取消本次导入</button>
        ${!directCatalog && stage.can_backfill ? '<button class="ghost" id="importBackfill">给现有聊天补图片和表情</button>' : ''}
        ${!directCatalog && (conversations.length || cards.length) ? '<button class="primary" id="importCommit">确认导入</button>' : ''}`}</div>
      </div>`, close => {
      const panel = $('importAssistant');
      const shown = () => panel.isConnected && !$('modal').hidden && S.space.id === space;
      let busy = false;
      dialogCancel = () => false;
      const log = panel.querySelector('[role="log"]');
      if (log) log.scrollTop = log.scrollHeight;
      if (chatting && !running && !waiting && !stage.search) $('importIntent')?.focus({preventScroll: true});
      function updateChoices() {
        if ($('importDraft')) $('importDraft').disabled = running || !helper || !(keys().length || description.trim() || card);
        if ($('importCommit')) $('importCommit').disabled = running || missingSpeaker() || !(card || keys().length);
        if ($('importBackfill')) $('importBackfill').disabled = running || waiting || !keys().length;
      }
      function rememberView() {
        if (done) return;
        viewSave = call('view', savedView(), true).catch(e => {
          if (shown()) $('importError').textContent = e.message;
          else toast(e.message);
        });
      }
      $('importClose').onclick = () => {
        rememberView();
        closingImportView = viewSave;
        close();
      };
      async function run(action, makeBody = () => ({}), finish = false) {
        if (busy) return;
        if (action === 'confirm' && worldWarnings.length &&
            !window.confirm(worldWarnings.join('\n') + '\n按预览保存这份世界书？')) return;
        busy = true;
        const controls = [...panel.querySelectorAll('button, textarea, input, select')]
          .filter(el => !el.disabled && el.id !== 'importClose');
        controls.forEach(el => el.disabled = true);
        // importError is skipped by the page translation (it also shows what the service said), so ours go through t
        const waitText = {confirm: '正在导入…', files: '正在准备导入预览…', find: '正在搜索已同意的文件夹…', wechat: '正在从微信读取聊天，大约要几秒…',
          qq: '正在从 QQ 读取聊天，一般十几秒，聊天多的会更久…'}[action];
        if (waitText) $('importError').textContent = window.I18N ? I18N.t(waitText) : waitText;
        const direct = action === 'wechat' || action === 'qq';
        try {
          if (viewSave) await viewSave;
          const body = await makeBody();
          if (!body || !shown()) {
            if (shown()) $('importError').textContent = error;
            return;
          }
          if (action === 'draft') {
            const estimate = await call('draft_estimate', body);
            if (!shown()) return;
            if (!confirmImportDraft(estimate, '确认将所选聊天交给已连接的成员分批阅读并起草角色卡？')) return;
            body.confirmation = estimate.confirmation;
          }
          const response = await call(direct ? 'catalog' : action, body);
          if (!shown()) return;
          if (finish) { close(); await onReady(response); }
          else {
            if (action === 'status' && response.state === stage.state && response.reply === stage.reply &&
                response.helper === stage.helper) {
              const progress = $('importDraftProgress');
              if (progress) progress.textContent = draftReadingStatus(response.draft_progress);
              setTimeout(() => { if (shown()) run('status'); }, waiting ? 2500 : 800);
              return;
            }
            if (response.draft_card && response.draft_card !== stage.draft_card) card = response.draft_card;
            stage = response;
            error = '';
            if (action === 'ask') { message = ''; directQuery = null; }
            if (direct || action === 'clear_catalog' || action === 'files' || action === 'find') directSelection.clear();
            if (action === 'files' || action === 'find') {
              if (body.direct_selection) selection.clear();
              const available = new Set(stage.conversations.map(item => item.id));
              selection = new Map([...selection].filter(([id]) => available.has(id)));
              owners = Object.fromEntries(Object.entries(owners).filter(([id]) => available.has(id)));
              roles = Object.fromEntries(Object.entries(roles).filter(([id]) => available.has(id)));
              if (!stage.cards.some(item => item.id === card)) card = '';
            }
            render();
            if (action === 'backfill_media') importFinished(space).catch(e => toast(e.message));
          }
        } catch (e) {
          if (shown()) {
            error = e.message;
            $('importError').textContent = error;
            if (action === 'status') setTimeout(() => { if (shown()) run('status'); }, 1500);
          } else {
            toast(e.message);
          }
        } finally {
          busy = false;
          if (shown()) controls.forEach(el => el.disabled = false);
        }
      }
      const bind = (id, action, body, finish) => {
        const button = $(id);
        if (button) button.onclick = () => run(action, body, finish);
      };
      bind('importFiles', 'files', async () => {
        const files = await pickChatSources(actionsIn(space), {include_cards: true});
        return files.length ? {files} : null;
      });
      if ($('importDescription')) {
        $('importDescription').oninput = e => { description = e.target.value; updateChoices(); };
        $('importDescription').onchange = rememberView;
      }
      if ($('importIntent')) {
        $('importIntent').oninput = e => { message = e.target.value; $('importAsk').disabled = !message.trim(); };
        $('importIntent').onchange = rememberView;
        $('importIntent').onkeydown = e => {
          if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
            e.preventDefault();
            $('importAsk').click();
          }
        };
      }
      panel.querySelectorAll('[data-import-pick]').forEach(el => el.onchange = () => {
        selection.set(el.dataset.importPick, el.checked);
        updateChoices();
        rememberView();
      });
      panel.querySelectorAll('[data-import-owner]').forEach(el => el.onchange = () => {
        owners[el.dataset.importOwner] = el.value;
        updateChoices();
        rememberView();
      });
      for (const [name, field] of [['profileSpeaker', 'speaker'], ['profileUser', 'user']]) {
        panel.querySelectorAll(field === 'speaker' ? '[data-profile-speaker]' : '[data-profile-user]').forEach(el => {
          el.onchange = () => {
            const item = conversations.find(row => row.id === el.dataset[name]);
            roles[item.id] = {...roles[item.id], [field]: el.value};
            updateChoices();
            rememberView();
          };
        });
      }
      panel.querySelectorAll('[name="import-card"]').forEach(el => el.onchange = () => {
        card = el.value;
        updateChoices();
        rememberView();
      });
      bind('importAsk', 'ask', () => ({message, conversations: keys()}));
      bind('importFind', 'find', () => ({search_id: stage.search.id}));
      bind('importSearchFolder', 'search_folder', () => ({search_id: stage.search.id}));
      bind('importDecline', 'decline_search');
      bind('importManual', 'mode', () => ({mode: 'manual'}));
      bind('importChat', 'mode', () => ({mode: 'chat'}));
      wireImportDirect(panel, directSelection, running || waiting, query => { directQuery = query; });
      bind('importWechat', 'wechat', () => ({direct: 'wechat'}));
      bind('importQQ', 'qq', () => ({direct: 'qq'}));
      bind('importDirectPreview', 'files', () => ({direct: directCatalog.platform, direct_selection: [...directSelection]}));
      bind('importDirectBack', 'clear_catalog');
      bind('importDraft', 'draft', () => {
        const chosen = keys();
        return {message: description, conversations: chosen, card: card || null,
          roles: makeProfile ? Object.fromEntries(conversations.filter(item => chosen.includes(item.id)).map(item => [item.id, pickedRoles(item)])) : {}};
      });
      bind('importIdentify', 'identify');
      bind('importBackfill', 'backfill_media', () => ({conversations: keys()}));
      bind('importCommit', 'confirm', () => {
        const chosen = keys();
        return {card: card || null, conversations: chosen, world_accepted: worldWarnings.length > 0,
          ...(makeProfile ? {roles: Object.fromEntries(conversations.filter(selected).map(item => [item.id, pickedRoles(item)]))} : {}),
          owners: Object.fromEntries(chosen.filter(id => owners[id]).map(id => [id, owners[id]]))};
      });
      bind('importNext', 'finish', undefined, true);
      bind('importSkip', 'cancel', undefined, true);
      updateChoices();
      if (running || waiting || chatting && !helper && !done)
        setTimeout(() => { if (shown()) run('status'); }, running ? 800 : 2500);
    });
  }
  return render();
}

function openWorkChatImport(space, label) {
  const call = actionsIn(space);
  let preview, saved;
  function render() {
    const items = preview?.conversations || [];
    return dialog('<div id="workImportPanel"><h2>导入工作聊天</h2><p data-i18n-skip>' + esc(label) + '</p>'
      + '<p class="muted">确认后，所选原话和配对媒体将保存在这个工作空间。空间里的成员可以翻到原话和来源。</p>'
      + '<button class="ghost" id="workImportFiles">选择文件</button>'
      + importWarnings(preview)
      + items.map((item, i) => '<div class="review-item">'
        + '<label data-i18n-skip><input type="checkbox" data-work-import-row="' + i + '" checked> ' + esc(item.title) + '</label>'
        + '<div class="muted" data-i18n-skip>' + esc(item.source + ' · ' + item.file + ' · ' + item.speakers.join('、')) + '</div>'
        + '<span>' + item.messages + ' 条原话</span>'
        + (item.media ? '<span> · ' + item.media + ' 个媒体，缺少 ' + item.missing_media + ' 个原件</span>' : '')
        + '<div class="row"><span>归属</span>'
        + (item.owner ? '<span data-i18n-skip>' + esc(preview.members[item.owner]) + '</span>'
          : '<select aria-label="归属" data-work-import-owner="' + i + '"><option value="">请选择</option>'
            + Object.entries(preview.members).map(([id, name]) => '<option data-i18n-skip value="' + esc(id) + '">' + esc(name) + '</option>').join('')
            + '</select>') + '</div></div>').join('')
      + (saved ? '<p>已导入 ' + saved.saved.length + ' 段，已有 ' + saved.existing.length + ' 段。</p>' : '')
      + '<div class="actions">' + (items.length ? '<button class="primary" id="workImportCommit">确认导入</button>' : '')
      + '<button class="ghost" data-close>关闭</button></div></div>', () => {
      const panel = $('workImportPanel');
      async function run(fn) {
        const controls = [...panel.querySelectorAll('input, select, button:not([data-close])')];
        controls.forEach(el => el.disabled = true);
        try {
          await fn();
          if (panel.isConnected && S.space.id === space) render();
        } catch (e) {
          if (panel.isConnected) {
            controls.forEach(el => el.disabled = false);
            toast(e.message);
          }
        }
      }
      $('workImportFiles').onclick = () => {
        run(async () => {
          const files = await pickChatSources(call);
          if (!files.length || !panel.isConnected || S.space.id !== space) return;
          preview = await call('chat_import_work_preview', {files});
          saved = null;
        });
      };
      if (items.length) $('workImportCommit').onclick = () => {
        const rows = [...panel.querySelectorAll('[data-work-import-row]:checked')];
        const conversations = rows.map(row => items[Number(row.dataset.workImportRow)].id);
        const owners = {};
        for (const row of rows) {
          const i = Number(row.dataset.workImportRow);
          if (!items[i].owner) {
            const value = panel.querySelector('[data-work-import-owner="' + i + '"]').value;
            if (!value) return toast('请选择这段聊天的归属：' + items[i].title);
            owners[items[i].id] = value;
          }
        }
        if (!conversations.length) return toast('请选择要导入的聊天。');
        run(async () => {
          saved = await call('chat_import_work_confirm', {id: preview.id, conversations, owners});
          preview = null;
        });
      };
    });
  }
  return render();
}

async function openChatImport(member, label, initialProfile = null) {
  const request = actionsIn(S.space.id), openingSpace = spaceTurn, openingDialog = dialogTurn;
  const call = (name, body = {}) => request('chat_import_' + name, {member, ...body});
  const states = {saved: '已导入原话', running: '正在整理', done: '整理完成', paused: '整理暂停'};
  const estimate = info => `<p class="muted">${importUsageHtml(info)}</p>`;
  const recallReport = report => {
    const words = items => `<span data-i18n-skip>${esc(items.join('、') || '—')}</span>`;
    const numbers = row => row.score !== undefined ? `关键词 ${(-row.rank).toPrecision(4)} × 时间权重 ${row.weight.toFixed(3)} = ${row.score.toPrecision(4)}`
      : row.hits !== undefined ? `本句命中 ${row.current_hits} 个 · 合并命中 ${row.hits} 个` : '';
    const list = rows => rows.map(row => `<div class="review-item"><b data-i18n-skip>${esc(row.title)}</b>
      ${row.source ? `<p data-i18n-skip>${esc(row.source)}</p>` : ''}
      <p>${esc(row.reason)}${numbers(row) ? ` · ${numbers(row)}` : ''}</p></div>`).join('') || '<p>没有可列出的候选。</p>';
    return `<p>半衰期 ${report.half_life} 天 · 衰减下限 ${report.minimum}</p>
      <p>本句片段 ${words(report.current)} · 带前文 ${words(report.merged)}</p>
      <p>近事窗口 ${report.days} 天 · 近事过滤的单字 ${words(report.recent_discarded)} · 导入记忆过滤的单字 ${words(report.import_discarded)}</p>
      <p>导入记忆检索词 ${words([report.import_terms])}</p>
      <h4>最近聊过的事</h4>${report.recent_reason ? `<p>${esc(report.recent_reason)}</p>` : list(report.recent)}
      <h4>导入的旧记忆</h4>${list(report.imported)}`;
  };
  let file, selected, plan, help, helpResult, ordinal = 0, speaker = '', user = '', rows = [], before = 0, nextPage;
  const showOriginals = async (source, after = 0, day = '', fromProfile = false, focusLine = 0) => {
    const got = await call('originals', {source, after, day});
    await dialog(`<h2 data-i18n-skip>${esc(got.title)}</h2>
      <label>按日期找原话 <input id="importOriginalDay" type="date" value="${esc(day)}"></label>
      ${got.lines.length ? got.lines.map(row => `<details class="review-item" ${row.line === focusLine ? 'open' : ''}><summary data-i18n-skip>#${row.line} · ${esc(row.speaker)}
        ${row.sent_at ? ` · ${esc(new Date(row.sent_at).toLocaleString())}` : ''}</summary>
        <p style="white-space:pre-wrap;overflow-wrap:anywhere" data-i18n-skip>${esc(row.text)}</p>
        ${row.media?.length ? `<p>导出里标有${esc(row.media.join('、'))}</p>` : ''}</details>`).join('') : '<p class="muted">这一天没有可显示的原话。</p>'}
      <div class="actions">${after ? '<button class="ghost" id="importFirst">回到开头</button>' : ''}
        ${got.after ? '<button class="ghost" id="importMore">下一页</button>' : ''}
        <button class="ghost" id="importReturn">${fromProfile ? '返回原主档案' : '返回导入'}</button></div>`, () => {
      $('importOriginalDay').onchange = e => showOriginals(source, 0, e.target.value, fromProfile).catch(err => toast(err.message));
      if ($('importFirst')) $('importFirst').onclick = () => showOriginals(source, 0, day, fromProfile).catch(e => toast(e.message));
      if ($('importMore')) $('importMore').onclick = () => showOriginals(source, got.after, day, fromProfile).catch(e => toast(e.message));
      $('importReturn').onclick = () => fromProfile ? showProfile(source).catch(e => toast(e.message)) : render();
    });
  };
  const showProfile = async (source, updated) => {
    const turn = dialogTurn, space = spaceTurn;
    const profile = updated || await call('profile', {source});
    if (turn !== dialogTurn || space !== spaceTurn || $('modal').hidden) return;
    const statuses = ['有依据', '样本不足', '未知', '明确拒绝'];
    const likeness = profile.likeness;
    const userProfileOpen = $('companionUserProfile')?.open;
    const dateLabel = date => !date ? '日期不详' : date.length === 7
      ? `约${date.slice(0, 4)}年${Number(date.slice(5))}月` : date;
    const historyItems = (items, kind) => items.map(item => `<details class="review-item" data-history-item="${kind}">
      <summary><span data-i18n-skip>${esc(item.text)}</span> · <span data-i18n-skip>${esc(dateLabel(item.start))}</span>
        ${kind === 'stage' ? `<span>至</span> ${item.current ? '<strong>现在</strong>' : `<span data-i18n-skip>${esc(dateLabel(item.end))}</span>`}` : ''}
        ${item.uncertain ? '<span>· 不确定</span>' : ''} ${item.locked ? '<span>· 已锁定</span>' : ''}</summary>
      <div class="row"><span>原话依据</span>${item.evidence.map(line => `<button class="ghost" data-profile-line="${line}">#${line}</button>`).join('')}</div>
      <label>${kind === 'event' ? '大事' : '关系阶段'} <textarea rows="2" maxlength="${kind === 'event' ? 100 : 40}" data-i18n-skip>${esc(item.text)}</textarea></label>
      <div class="row"><label>${kind === 'event' ? '日期' : '开始日期'} <input data-history-start type="text" maxlength="10"
        placeholder="YYYY-MM-DD" value="${esc(item.start)}"></label>
      ${kind === 'stage' && !item.current ? `<label>结束日期 <input data-history-end type="text" maxlength="10"
        placeholder="YYYY-MM-DD" value="${esc(item.end)}"></label>` : ''}
      <label><input data-history-uncertain type="checkbox" ${item.uncertain ? 'checked' : ''}>不确定</label></div>
      <div class="row"><button class="ghost" data-history-edit="${esc(item.id)}">保存</button>
        <button class="ghost" data-history-edit="${esc(item.id)}" data-history-delete>删除</button></div>
      </details>`).join('');
    await dialog(`<div id="originalProfile">
      <h2>原主档案</h2><p data-i18n-skip>${esc(profile.title)}</p>
      <section id="profileEvents"><h3>大事</h3>
        ${historyItems(profile.history?.events || [], 'event') || '<p class="muted">还没有可核对的大事。</p>'}</section>
      <section id="profileTimeline"><h3>关系时间线</h3>
        ${historyItems(profile.history?.timeline || [], 'stage') || '<p class="muted">还没有可核对的关系阶段。</p>'}</section>
      <section id="profileResume" class="review-item"><h3>续聊设定</h3>
        <p class="muted">同一位陪伴成员的档案共用这三栏。保存后，下次单聊生效。</p>
        ${[['from', '从哪段接着聊'], ['history', '补充已经发生的事'], ['setting', '以后采用的设定']].map(([key, label]) =>
          `<label>${label} <textarea rows="2" maxlength="500" data-resume-field="${key}" ${profile.running ? 'disabled' : ''}
            data-i18n-skip>${esc(profile.creation_settings?.resume?.[key] || '')}</textarea></label>`).join('')}
        <button class="ghost" id="saveProfileResume" ${profile.running ? 'disabled' : ''}>保存续聊设定</button>
      </section>
      <details class="review-item" id="companionUserProfile" ${userProfileOpen ? 'open' : ''}><summary>她对你的了解</summary>
        <p class="muted">同一位陪伴成员的档案共用这些资料。保存后锁定该栏，清空并保存可解除锁定。</p>
        ${(profile.user_profile || []).map(item => `<div class="review-item" data-user-profile>
          <label>${esc(item.label)} <input type="text" maxlength="60" value="${esc(item.value)}" ${item.key === 'birthday' ? 'placeholder="如 5月20日"' : ''} data-i18n-skip></label>
          <button class="ghost" data-user-profile-save="${esc(item.key)}">保存</button>
          <span>${item.locked ? '已锁定' : item.value ? '' : '待了解'}</span>
        </div>`).join('')}
      </details>
      <h3>原主绝不会丢的特点</h3>
      <p class="muted">你确认或手动添加后生效，只有你能修改。</p>
      ${profile.traits.map(trait => `<details class="review-item">
        <summary data-i18n-skip>${trait.confirmed ? '已确认' : '待确认'} · ${esc(trait.value)}</summary>
        ${trait.evidence.length ? `<div class="row"><span>起草时的原话依据</span>${trait.evidence.map(line =>
          `<button class="ghost" data-profile-line="${line}">#${line}</button>`).join('')}</div>` : ''}
        <label>特点 <textarea rows="2" maxlength="1500" ${profile.running ? 'disabled' : ''} data-i18n-skip>${esc(trait.value)}</textarea></label>
        <div class="row"><button class="ghost" data-profile-trait="${esc(trait.id)}" ${trait.confirmed ? '' : 'data-trait-confirm'}
          ${profile.running ? 'disabled' : ''}>${trait.confirmed ? '保存' : '确认这条特点'}</button>
          <button class="ghost" data-profile-trait="${esc(trait.id)}" data-trait-delete ${profile.running ? 'disabled' : ''}>删除此条</button></div>
      </details>`).join('')}
      <details class="review-item"><summary>手动添加特点</summary>
        <label>特点 <textarea rows="2" maxlength="1500" ${profile.running ? 'disabled' : ''} data-i18n-skip></textarea></label>
        <button class="ghost" data-profile-trait="" ${profile.running ? 'disabled' : ''}>添加并确认</button>
      </details>
      ${profile.running || profile.traits_drafted ? '' : '<button class="ghost" id="draftProfileTraits">从原话起草候选</button>'}
      ${profile.reading?.traits?.state === 'paused' ? `<p class="muted">${draftReadingStatus(profile.reading.traits)}</p>` : ''}
      ${profile.trait_conflicts.length ? `<h4>待你核对的冲突</h4>${profile.trait_conflicts.map(conflict => `<details class="review-item">
        <summary data-i18n-skip>${esc(conflict.day)} · ${esc(conflict.value)}</summary>
        <p data-i18n-skip>${esc(conflict.reason)}</p>
        ${conflict.experience ? `<p>经历依据 · <span data-i18n-skip>${esc(conflict.experience)}</span></p>` : ''}
        <button class="ghost" data-profile-conflict="${conflict.id}">标为已处理</button></details>`).join('')}` : ''}
      <h3>还像原主吗</h3>
      ${likeness ? `<p class="muted">最近检查 · ${esc(likeness.day)}</p>
        ${likeness.traits?.map(trait => `<details class="review-item">
          <summary data-i18n-skip>${esc(trait.value)} · ${esc(trait.status)}</summary>
          <p>${trait.core ? '你确认的核心特点' : `原主依据 · <span data-i18n-skip>${esc(trait.source)}</span>`}</p>
          ${trait.reason ? `<p data-i18n-skip>${esc(trait.reason)}</p>` : ''}
          ${trait.experience ? `<p>经历依据 · <span data-i18n-skip>${esc(trait.experience['事项'])} · ${esc(trait.experience['时间'])}
            ${esc(trait.experience['结果'] || trait.experience['进度'] || '')}</span></p>` : ''}</details>`).join('') ||
          `<p class="muted">${likeness.traits ? '目前没有足够依据列出特点。' : '本次没有得到可核对的特点结果。'}</p>`}
        <h4>说话风格提醒</h4>
        ${likeness.style.map(item => `<p>${esc(item.label)} · 原主 ${esc(item.before)}，现在 ${esc(item.after)}</p>`).join('') ||
          `<p class="muted">${Math.min(...likeness.style_samples) < 3 ? '样本还不够。' : '没有明显偏离。'}</p>`}`
        : `<p class="muted">${S.life ? '第一次检查会在生活聊天的每日回看后进行。' : '请在生活区查看检查结果。'}</p>`}
      ${profile.entries.map(entry => `<details class="review-item">
        <summary>${esc(entry.label)} · ${esc(entry.status)}${entry.edited ? ' · 已修改' : ''}</summary>
        <p>样本 ${entry.samples} 条 · ${entry.span.length ? entry.span.map(stamp => esc(new Date(stamp).toLocaleString())).join(' — ') : '时间未知'}</p>
        ${entry.evidence.length ? `<div class="row"><span>${entry.edited ? '导入时的原话示例' : '原话示例'}</span>${entry.evidence.map(line =>
          `<button class="ghost" data-profile-line="${line}">#${line}</button>`).join('')}</div>` : ''}
        <label>内容 <textarea rows="${entry.label === '互动方式' ? 6 : 2}" maxlength="1500" ${profile.running ? 'disabled' : ''}
          data-i18n-skip>${esc(entry.value)}</textarea></label>
        <label>可靠程度 <select ${profile.running ? 'disabled' : ''}>${statuses.map(status =>
          `<option value="${status}" ${status === entry.status ? 'selected' : ''}>${status}</option>`).join('')}</select></label>
        ${entry.initial ? `<details><summary>导入时的档案</summary><p>${esc(entry.initial.status)}</p>
          <p style="white-space:pre-wrap;overflow-wrap:anywhere" data-i18n-skip>${esc(entry.initial.value)}</p></details>` : ''}
        <div class="row"><button class="ghost" data-profile-edit="${esc(entry.id)}" ${profile.running ? 'disabled' : ''}>保存</button>
          <button class="ghost" data-profile-edit="${esc(entry.id)}" data-profile-delete ${profile.running ? 'disabled' : ''}>删除此条</button></div>
      </details>`).join('') || '<p>档案里没有条目。</p>'}
      ${profile.running ? `<p role="status" id="profileReadingStatus">${draftReadingStatus(profile.reading?.[profile.drafting]) || '正在准备阅读…'}</p>` : profile.can_draft
        ? `<p class="muted">${draftReadingStatus(profile.reading?.interactions)}</p><button class="ghost" id="draftOriginalProfile">起草互动方式</button>` : ''}
      <details id="profileMemories"><summary>从旧聊天整理出的记忆</summary><div id="profileMemoryRows"></div>
        <button class="ghost" id="profileMemoryMore" hidden>再看 20 条</button></details>
      <div class="actions"><button class="ghost" id="profileBack">返回导入</button><button class="ghost" data-close>关闭</button></div>
    </div>`, () => {
      const panel = $('originalProfile');
      const shown = () => panel.isConnected && !$('modal').hidden && space === spaceTurn;
      const memoryRows = $('profileMemoryRows'), more = $('profileMemoryMore'), fold = $('profileMemories');
      const memoryStatus = item => `<p>${esc(item.state_label)}${item.pinned ? ' · 已固定' : ''}</p>
        ${item.review_note ? `<p data-i18n-skip>${esc(item.review_note)}</p>` : ''}
        <button class="ghost" data-memory-action="${item.memory_state === 'active' ? (item.pinned ? 'unpin' : 'pin') : 'restore'}">
          ${item.memory_state === 'active' ? (item.pinned ? '取消固定' : '固定此条') : '恢复并固定'}</button>`;
      let after = 0;
      const loadMemories = async () => {
        more.disabled = true;
        try {
          const {items, after: next} = await call('memories', {source, after});
          if (!shown()) return;
          memoryRows.insertAdjacentHTML('beforeend', items.map(item => `<div class="review-item" data-memory-part="${item.part}">
            <b data-i18n-skip>${esc(item.title)}</b><p data-i18n-skip>${esc(item.body)}</p>
            <p>发生时间 ${item.occurred_at ? esc(new Date(item.occurred_at).toLocaleString()) : '时间不明'} · 重要度 ${item.importance ?? '未评'}${item.private ? ' · 私密' : ''}</p>
            ${item.summary ? `<p data-i18n-skip>${esc(item.summary)}</p>` : ''}
            <div data-memory-status>${memoryStatus(item)}</div>
            </div>`).join('') || '<p>还没有整理出的记忆。</p>');
          after = next;
          more.hidden = next === null;
        } catch (e) { if (shown()) toast(e.message); }
        finally { more.disabled = false; }
      };
      fold.ontoggle = () => { if (fold.open && !more.disabled && !memoryRows.firstChild) loadMemories(); };
      more.onclick = loadMemories;
      memoryRows.onclick = async e => {
        const button = e.target.closest('[data-memory-action]');
        if (!button || button.disabled) return;
        const action = button.dataset.memoryAction, part = Number(button.closest('[data-memory-part]').dataset.memoryPart);
        button.disabled = true;
        try {
          const state = await call(action === 'restore' ? 'memory_restore' : 'memory_pin', {source, part, pinned: action === 'pin'});
          if (shown() && button.isConnected) {
            const status = button.closest('[data-memory-status]');
            status.innerHTML = memoryStatus(state);
            status.querySelector('button').focus();
          }
        } catch (e) { if (shown()) toast(e.message); }
        finally { button.disabled = false; }
      };
      const perform = (button, action, body) => async () => {
        const controls = [...panel.querySelectorAll('button:not([data-close])')].filter(el => !el.disabled);
        controls.forEach(el => el.disabled = true);
        try {
          const request = {source, ...body()};
          if (action === 'profile_draft') {
            const estimate = await call('profile_estimate', request);
            if (!shown()) return;
            if (!confirmImportDraft(estimate, '确认用陪伴成员的模型分批阅读并起草？')) {
              controls.forEach(el => el.disabled = false);
              return;
            }
            request.confirmation = estimate.confirmation;
          }
          const result = await call(action, request);
          if (shown()) await showProfile(source, result);
        } catch (e) {
          if (shown()) { controls.forEach(el => el.disabled = false); toast(e.message); button.focus(); }
        }
      };
      for (const button of panel.querySelectorAll('[data-profile-line]')) {
        const line = Number(button.dataset.profileLine);
        button.onclick = () => showOriginals(source, line - 1, '', true, line).catch(e => toast(e.message));
      }
      for (const button of panel.querySelectorAll('[data-history-edit]')) {
        const row = button.closest('[data-history-item]'), deleting = button.hasAttribute('data-history-delete');
        const save = perform(button, 'profile_edit', () => ({
          category: row.dataset.historyItem, entry: button.dataset.historyEdit, delete: deleting,
          value: row.querySelector('textarea').value, start: row.querySelector('[data-history-start]').value.trim(),
          end: row.querySelector('[data-history-end]')?.value.trim() || '',
          uncertain: row.querySelector('[data-history-uncertain]').checked
        }));
        button.onclick = () => { if (!deleting || window.confirm('删除这条档案内容？')) save(); };
      }
      for (const button of panel.querySelectorAll('[data-profile-edit]')) {
        const details = button.closest('details');
        const deleting = button.hasAttribute('data-profile-delete');
        const save = perform(button, 'profile_edit', () => ({
          entry: button.dataset.profileEdit, revision: profile.revision, delete: deleting,
          value: details.querySelector('textarea').value, status: details.querySelector('select').value
        }));
        button.onclick = () => { if (!deleting || window.confirm('删除这条档案内容？')) save(); };
      }
      for (const button of panel.querySelectorAll('[data-profile-trait]')) {
        const deleting = button.hasAttribute('data-trait-delete');
        const save = perform(button, 'profile_edit', () => ({
          category: 'trait', entry: button.dataset.profileTrait || null, revision: profile.revision, delete: deleting,
          confirm: button.hasAttribute('data-trait-confirm'), value: button.closest('details').querySelector('textarea').value
        }));
        button.onclick = () => { if (!deleting || window.confirm('删除这条特点？')) save(); };
      }
      for (const button of panel.querySelectorAll('[data-user-profile-save]')) {
        button.onclick = perform(button, 'profile_edit', () => ({
          category: 'user_profile', entry: button.dataset.userProfileSave,
          value: button.closest('[data-user-profile]').querySelector('input').value
        }));
      }
      $('saveProfileResume').onclick = perform($('saveProfileResume'), 'profile_edit', () => ({
        category: 'resume', resume: Object.fromEntries([...panel.querySelectorAll('[data-resume-field]')]
          .map(input => [input.dataset.resumeField, input.value]))
      }));
      for (const button of panel.querySelectorAll('[data-profile-conflict]')) {
        button.onclick = perform(button, 'profile_edit', () => ({category: 'trait_conflict', conflict: Number(button.dataset.profileConflict)}));
      }
      if ($('draftProfileTraits')) $('draftProfileTraits').onclick = perform($('draftProfileTraits'), 'profile_draft', () => ({category: 'trait'}));
      if ($('draftOriginalProfile')) $('draftOriginalProfile').onclick = perform($('draftOriginalProfile'), 'profile_draft', () => ({}));
      $('profileBack').onclick = async () => {
        try { await refreshImports(); if (shown()) render(); } catch (e) { if (shown()) toast(e.message); }
      };
      if (profile.running) {
        const poll = async () => {
          if (!shown()) return;
          try {
            const next = await call('profile', {source});
            if (shown()) {
              if (next.running) {
                $('profileReadingStatus').textContent = draftReadingStatus(next.reading?.[next.drafting]) || '正在准备阅读…';
                setTimeout(poll, 900);
              }
              else {
                await showProfile(source, next);
                if (profile.drafting === 'traits' && !next.traits_drafted) toast('这次没有生成可核对的特点草稿，可以重新起草。');
                if (profile.drafting === 'interactions' && next.can_draft) toast('这次没有生成可核对的互动草稿，可以重新起草。');
              }
            }
          } catch (e) { if (shown()) toast(e.message); }
        };
        setTimeout(poll, 900);
      }
    });
  };
  const choose = async index => {
    selected = await call('select', {id: file.id, ordinal: index});
    ordinal = index;
    const only = role => {
      const found = selected.speakers.filter(o => o.role === role);
      return found.length === 1 ? found[0].name : '';
    };
    speaker = only('assistant');
    user = only('user');
    plan = help = helpResult = null;
  };
  const refreshImports = async (cursor = before) => {
    const result = await call('status', {before: cursor});
    rows = result.imports;
    before = cursor;
    nextPage = result.before;
  };
  function render() {
    const options = value => selected.speakers.map(o => `<option data-i18n-skip value="${esc(o.name)}" ${o.name === value ? 'selected' : ''}>${esc(o.name)}</option>`).join('');
    return dialog(`<div id="chatImportPanel"><h2><span data-i18n-skip>${esc(label)}</span> · 导入聊天记录</h2>
      <button class="ghost" id="chatImportFile">选择文件</button>
      <p class="muted">可选多份聊天导出文件。支持 JSON、JSONL、TXT、CSV 和 ZIP。包内媒体按原话配对，导入后可下载。</p>
      ${importWarnings(file)}
      ${file ? (file.choices.length ? `<div class="review-item">
        <label>要导入的聊天 <select id="chatImportChoice">${file.choices.map((item, i) => `<option data-i18n-skip value="${i}"
          ${i === ordinal ? 'selected' : ''}>${esc(item.title)} · ${item.turns}</option>`).join('')}</select></label>
        ${file.sources?.[ordinal]?.media ? `<p class="muted">媒体 ${file.sources[ordinal].media} 个，缺少原件 ${file.sources[ordinal].missing_media} 个。</p>` : ''}
        ${selected.missing_time ? `<p class="muted">${missingImportTime}</p>` : ''}
        <div class="row"><label>哪位发言人对应她 <select id="chatImportSpeaker"><option value="">请选择</option>${options(speaker)}</select></label>
          <label>哪位是你 <select id="chatImportUser"><option value="">未指定</option>${options(user)}</select></label></div>
        <details><summary>预览发言</summary>${selected.sample.map(row => `<p style="white-space:pre-wrap;overflow-wrap:anywhere" data-i18n-skip>
          <b>${esc(row.speaker)}</b> ${esc(row.text)}</p>`).join('')}</details>
        <button class="ghost" id="chatImportEstimate" ${!speaker || user === speaker ? 'disabled' : ''}>查看预计用量</button>
        ${plan ? `<div class="review-item" id="chatImportPlan">
          <p>将保存 ${plan.turns} 条原话，其中 ${plan.own_lines} 条是她自己的原话。</p>${estimate(plan)}
          <p class="muted">导入后可以查看原主档案。只导入原话不会调用模型。确认整理后，由她的模型在后台整理，并在样本足够时起草互动方式。</p>
          <div class="row"><button class="ghost" id="chatImportOnly">只导入原话</button>
            <button class="primary" id="chatImportStart" ${plan.requests ? '' : 'disabled'}>确认导入并整理</button></div></div>` : ''}
      </div>` : '<p class="muted">本地没认出聊天格式。可以用 AI 辨认样本，或换一份带发言人名称的文本。</p>') : ''}
      ${file?.can_help ? `<div class="row"><button class="ghost" id="chatImportHelp" ${helpResult?.state === 'running' ? 'disabled' : ''}>让 AI 辨认格式</button></div>` : ''}
      ${help ? `<div class="review-item">${estimate(help)}
        <details><summary>查看将发送给模型的样本</summary><p style="white-space:pre-wrap;overflow-wrap:anywhere" data-i18n-skip>${esc(help.sample)}</p></details>
        <button class="primary" id="chatImportHelpStart">确认辨认</button></div>` : ''}
      ${helpResult ? `<p id="chatImportHelpResult" class="muted">${helpResult.state === 'done'
        ? `<span data-i18n-skip>${esc(helpResult.text)}</span>` : helpResult.state === 'running' ? '正在辨认格式…' : '这次辨认暂停，可以重新确认。'}</p>` : ''}
      ${S.life && S.dev ? `<details class="review-item"><summary>记忆调试</summary>
        <form id="recallDebug"><label>试一句话 <input name="query" required maxlength="2000"></label>
          <div class="row"><label><input type="checkbox" name="prior"> 带上当前聊天栏的前文</label>
          <label>半衰期（天） <input name="halfLife" type="number" min="1" max="3650" placeholder="默认"></label>
          <label>衰减下限 <input name="floor" type="number" min="0" max="1" step="0.01" placeholder="默认"></label>
          <button class="ghost">查看召回</button></div></form><div id="recallDebugResult" aria-live="polite"></div></details>` : ''}
      <h3>已导入的聊天</h3><div id="chatImportHistory"></div>
      <div class="actions"><button class="ghost" id="chatImportBack">返回设置</button><button class="ghost" data-close>关闭</button></div>
      </div>`, () => {
      const panel = $('chatImportPanel');
      const stillHere = () => panel.isConnected && !$('modal').hidden;
      const debug = $('recallDebug');
      if (debug) debug.onsubmit = async e => {
        e.preventDefault();
        const button = debug.querySelector('button'), result = $('recallDebugResult');
        const form = debug.elements;
        button.disabled = true;
        result.textContent = '正在查找…';
        try {
          const report = await call('recall_debug', {text: form.query.value, lane, context: form.prior.checked,
            half_life: form.halfLife.value ? form.halfLife.valueAsNumber : undefined,
            minimum: form.floor.value ? form.floor.valueAsNumber : undefined});
          if (stillHere()) result.innerHTML = recallReport(report);
        } catch (error) { if (stillHere()) result.textContent = error.message; }
        finally { button.disabled = false; }
      };
      const bind = (id, event, fn) => {
        const el = $(id);
        if (!el) return;
        el[event] = async e => {
          const controls = [...panel.querySelectorAll('input, select, button:not([data-close])')].filter(x => !x.disabled);
          controls.forEach(x => x.disabled = true);
          try { await fn(e); if (stillHere()) render(); }
          catch (err) { if (stillHere()) { controls.forEach(x => x.disabled = false); toast(err.message); } }
        };
      };
      const history = () => {
        const cards = rows.map(row => `<div class="review-item"><b data-i18n-skip>${esc(row.title)}</b>
          <div class="row"><span>${states[row.state] || states.paused}</span><span>${row.done} / ${row.total}</span>
            <button class="ghost" data-import-originals="${row.id}">看原话</button>
            <button class="ghost" data-import-profile="${row.id}">原主档案${row.profile_running ? '（处理中）' : ''}</button>
            ${row.has_package ? `<button class="ghost" data-import-package="${row.id}">下载聊天与媒体</button>` : ''}</div>
          ${row.state === 'paused' ? '<p class="muted">重新选择同一份文件，可查看剩余用量并继续。</p>' : ''}</div>`).join('')
          || '<p class="muted">还没有导入的聊天。</p>';
        $('chatImportHistory').innerHTML = cards + `<div class="row">
          ${before ? '<button class="ghost" id="importRecent">返回最近导入</button>' : ''}
          ${nextPage ? '<button class="ghost" id="importOlder">更早的导入</button>' : ''}</div>`;
        for (const [id, cursor] of [['importRecent', 0], ['importOlder', nextPage]]) {
          bind(id, 'onclick', () => refreshImports(cursor));
        }
        $('chatImportHistory').querySelectorAll('[data-import-originals]').forEach(b =>
          b.onclick = () => showOriginals(Number(b.dataset.importOriginals)).catch(e => toast(e.message)));
        $('chatImportHistory').querySelectorAll('[data-import-profile]').forEach(b =>
          b.onclick = () => showProfile(Number(b.dataset.importProfile)).catch(e => toast(e.message)));
        $('chatImportHistory').querySelectorAll('[data-import-package]').forEach(b => b.onclick = async () => {
          try {
            const {name, data} = await call('package', {source: Number(b.dataset.importPackage)});
            const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
            const url = URL.createObjectURL(new Blob([bytes], {type: 'application/zip'}));
            const link = document.createElement('a');
            link.href = url; link.download = name; link.click();
            setTimeout(() => URL.revokeObjectURL(url), 30000);
          } catch (e) { toast(e.message); }
        });
      };
      history();
      const poll = async () => {
        if (!stillHere()) return;
        try {
          await refreshImports();
          if (!stillHere()) return;
          history();
          if (helpResult?.state === 'running') {
            helpResult = await call('help_status', {id: file.id});
            if (stillHere() && helpResult.state !== 'running') return render();
          }
          if (rows.some(r => r.state === 'running' || r.profile_running) || helpResult?.state === 'running') setTimeout(poll, 900);
        } catch (e) { if (stillHere()) toast(e.message); }
      };
      if (rows.some(r => r.state === 'running' || r.profile_running) || helpResult?.state === 'running') setTimeout(poll, 900);
      bind('chatImportFile', 'onclick', async () => {
        const files = await pickChatSources(request);
        if (!files.length || !stillHere()) return;
        file = await call('preview_files', {files});
        selected = plan = help = helpResult = null;
        if (file.choices.length) await choose(0);
      });
      bind('chatImportChoice', 'onchange', e => choose(Number(e.target.value)));
      bind('chatImportSpeaker', 'onchange', e => { speaker = e.target.value; plan = null; });
      bind('chatImportUser', 'onchange', e => { user = e.target.value; plan = null; });
      bind('chatImportEstimate', 'onclick', async () => {
        plan = await call('plan', {id: file.id, ordinal, speaker, user});
      });
      for (const [id, organize] of [['chatImportOnly', false], ['chatImportStart', true]]) {
        bind(id, 'onclick', async () => {
          await call('start', {id: file.id, plan: plan.id, organize});
          plan = null;
          await refreshImports(0);
        });
      }
      bind('chatImportHelp', 'onclick', async () => {
        help = await call('help_estimate', {id: file.id, ordinal});
      });
      bind('chatImportHelpStart', 'onclick', async () => {
        helpResult = await call('help_start', {id: file.id, confirmation: help.confirmation});
        help = null;
      });
      $('chatImportBack').onclick = () => openSettings();
    });
  }
  try {
    await refreshImports();
    if (openingSpace !== spaceTurn || openingDialog !== dialogTurn || (initialProfile && $('modal').hidden)) return;
    const shown = await render();
    if (shown && initialProfile) await showProfile(initialProfile);
  } catch (e) { toast(e.message); }
}

// Settings being drawn or about to be drawn again: a question asked from the page (a tick's explanation, an install's
// follow-up) closes the window for a moment, but the user has not left the settings (Codex review 2026-11-28).
let pageComing = 0;
let installAsk = Promise.resolve(), installAsking = 0;  // the install follow-ups in line, and how many are waiting
async function openMemoryOwnership(life = false, after = 0) {
  let data;
  try { data = await act('memory_ownership', {life, after}); }
  catch (error) { return toast(error.message); }
  const targets = (member, common) => (common ? '<option value="*">角色通用资料</option>' : '') +
    data.targets.filter(s => !life || s.members.includes(member))
      .map(s => `<option value="${esc(s.id)}">${esc(s.name)}</option>`).join('');
  const entries = [
    ...(data.home || []).map(h => ({label:h.member + ' · ' + h.label, body:h.text})),
    ...data.notes.map(n => ({kind:'note', id:n.id, label:n.member + ' · ' + n.title, body:n.body, options:targets(n.member, false)})),
    ...data.profiles.map(p => ({kind:'profile', member:p.member, field:p.field, label:p.member + ' · ' + p.label,
                               body:p.value, options:targets(p.member, true)})),
    ...data.pages.map(p => ({label:p.member + ' · 升级前的我是谁', body:p.text})),
    ...data.pages.flatMap(p => p.paragraphs.flatMap((line, index) => line.trim() ?
      [{kind:'paragraph', member:p.member, index, label:p.member + ' · 升级前的我是谁', body:line}] : [])),
  ];
  dialog(`<h2>旧记忆待认领</h2><div class="row">
      <button class="ghost" id="ownershipWork">工作区</button><button class="ghost" id="ownershipLife">陪伴区</button></div>
    ${entries.map((e, index) => `<details class="review-item"><summary data-i18n-skip>${esc(e.label)}</summary>
      <p style="white-space:pre-wrap" data-i18n-skip>${esc(e.body)}</p>
      ${e.options ? `<select id="memoryOwner${index}">${e.options}</select>` : ''}
      ${e.options || e.kind === 'paragraph' ? `<button class="ghost" data-memory-claim="${index}">
        ${e.kind === 'paragraph' ? '这段属于角色本人' : '确认归属'}</button>` : ''}</details>`).join('') || '<p class="muted">没有待认领的旧记忆。</p>'}
      <div class="actions">${data.next ? '<button class="ghost" id="ownershipMore">下一页</button>' : ''}
      <button class="ghost" id="ownershipBack">返回设置</button></div>`, () => {
    $('ownershipWork').onclick = () => openMemoryOwnership(false);
    $('ownershipLife').onclick = () => openMemoryOwnership(true);
    $('ownershipBack').onclick = () => openSettings();
    if ($('ownershipMore')) $('ownershipMore').onclick = () => openMemoryOwnership(life, data.next);
    $('dialog').querySelectorAll('[data-memory-claim]').forEach(button => button.onclick = async () => {
      const index = Number(button.dataset.memoryClaim);
      const {kind, id, member, field, index: paragraph} = entries[index];
      try {
        await act('memory_ownership_claim', {life, kind, id, member, field, index:paragraph,
                                             space:$('memoryOwner' + index)?.value});
        toast('已确认归属。');
        await openMemoryOwnership(life, after);
      } catch (error) { toast(error.message); }
    });
  });
}

// Voice settings and the new-companion voice page show the same tuning panel; voice.js wires it.
function tuningPanel(id, title, saveLabel, note = '') {
  return `<div id="${id}" hidden>
      <h3>${title}</h3>${note ? `<p class="muted">${note}</p>` : ''}
      <div class="voice-tuning-sliders">
        ${[['pitch', '音高（半音）', -3, 3, 0], ['speed', '语速', 85, 115, 100],
           ['brightness', '明暗（dB）', -3, 3, 0]].map(([name, label, min, max, value]) =>
          `<label><span>${label}</span><input type="range" name="${name}" min="${min}" max="${max}" value="${value}" disabled>
            <output aria-hidden="true"></output></label>`).join('')}
      </div>
      <div class="row">
        <button type="button" class="ghost" id="${id}Preview" data-tune="preview" disabled>
          <span aria-hidden="true">🔊</span> <span>试听</span></button>
        <button type="button" class="ghost" id="${id}Reset" data-tune="reset" disabled>恢复默认</button>
        <button type="button" class="ghost" id="${id}Save" data-tune="save" disabled>${saveLabel}</button>
      </div>
      <p class="muted" id="${id}Status" data-tune="status" role="status"></p>
    </div>`;
}

async function openSettings(look = false, seen = null, info = null) {
  pageComing++;
  try {
    if (look && $('modal').hidden) {
      if (!await dialog('<h2>设置</h2><p role="status">正在读取…</p><div class="actions"><button class="ghost" data-close>关闭</button></div>')) return;
      const loading = dialogTurn;
      const turn = histSpaceTurn;
      seen = await lookInbox(S.space.id);
      if (dialogTurn !== loading || $('modal').hidden || turn !== histSpaceTurn) return;
      return await drawSettings(false, seen, info, loading);
    }
    return await drawSettings(look, seen, info);
  } finally { pageComing--; }
}
async function drawSettings(look, seen, info, loading = null) {  // true once the page is showing (dialog)
  const space = S.space.id, turn = histSpaceTurn, act = actionsIn(space);
  const abandoned = () => turn !== histSpaceTurn || (loading !== null && (dialogTurn !== loading || $('modal').hidden));
  if (look) seen = await lookInbox(space);
  if (abandoned()) return;
  try { info ||= await api(spacePath('/api/settings', space)); }
  catch (e) {
    if (abandoned()) return;
    if (loading !== null) $('dialog').querySelector('[role="status"]').textContent = e.message;
    return toast(e.message);
  }
  if (abandoned()) return;
  // Install follow-ups go one at a time (Codex review 2026-11-28: two installs coming back close together had the
  // second question replace the first, which then waited forever). A redraw waits for the questions before it, and
  // a question answered while another is lined up leaves the redraw to the last one.
  if (seen && seen.installed && seen.installed.length) {
    installAsking++;
    const asked = installAsk.then(() => turn === histSpaceTurn && afterInstall(seen.installed, info.skill_spaces, space));
    installAsk = asked.catch(() => {});
    let shown; try { shown = await asked; } finally { installAsking--; }
    if (turn !== histSpaceTurn) return;
    if (shown) return installAsking ? true : openSettings();
  } else {
    await installAsk;
    if (abandoned()) return;
  }
  const version = `当前版本：${info.version === 'dev' ? '源码直接运行（开发中）' : info.version}` + (info.pending ? `；新版本 ${info.pending} 下次打开时生效` : '')
    + (info.failed ? `；上次新版本 ${info.failed.version} 没能打开，已自动退回` : '');
  // Member cards (user 2026-11-22: a whole name box with the company's mark, not a row of "添加 X…" buttons).
  // Connected ones on top; below, every way to add one. Codex, Claude and GPT open "怎么连" (sign-in or key), so the
  // OpenAI and Anthropic keys are not offered twice; GPT or Claude by key shows as herself.
  const card = (mark, name, sub, attrs, more = '', on = !!more) => `<${more ? 'div' : 'button'} class="brand-card${on ? ' live' : ''}" ${attrs}>${Brands.mark(mark)}
      <span class="brand-text"><b${attrs === 'id="addCustom"' ? '' : ' data-i18n-skip'}>${esc(name)}</b><small>${sub}</small>${more}</span></${more ? 'div' : 'button'}>`;
  // info.connections, not S.members: from the life area S.members holds only the companions (Codex 11-22)
  const builtinIds = info.builtin.map(b => b.id), live = [], toAdd = [], who = id => info.connections.find(x => x.id === id);
  for (const b of info.builtin) {
    const m = who(b.id);
    if (b.hidden) toAdd.push(card(b.id, b.label, '点击添加，重新打开后可登录或填密钥', `data-unhide="${esc(b.id)}"`));
    else if (m && connected(m)) live.push(card(b.id, b.label, `<span>${m.by_key ? 'API 密钥' : '订阅登录'}</span> · <span>点一下换连法</span>`, `data-connect="${esc(b.id)}"`, '', true));
    else if (m) toAdd.push(card(b.id, b.label, '用你的订阅登录，或者填 API 密钥', `data-connect="${esc(b.id)}"`));
    else toAdd.push(card(b.id, b.label, '已添加，重新打开软件后可连接', 'disabled'));
  }
  // without her key she is not connected: listed with the ones to add, until the key is filled in (Codex 11-22)
  for (const a of info.added.filter(a => !builtinIds.includes(a.id))) (a.has_key ? live : toAdd).push(card(a.preset, a.label,
    `<span data-i18n-skip>${esc(a.model)}</span> · <span>${a.has_key ? '已填密钥' : '缺密钥'}</span>`, '',
    `<span class="row"><button class="ghost" data-rekey="${esc(a.id)}" data-name="${esc(a.label)}">${a.has_key ? '更换密钥' : '补填密钥'}</button><button class="ghost" data-remove="${esc(a.id)}" data-name="${esc(a.label)}">删除</button></span>`, a.has_key));
  for (const p of availablePresets(info))
    toAdd.push(card(p.id, p.label, p.local ? '这台电脑上的模型，不用密钥' : '填 API 密钥', `data-key="${esc(p.id)}"`));
  toAdd.push(card('api', '其他 API 服务', '兼容 OpenAI 接口的服务，或本机模型服务', 'id="addCustom"'));
  const power = info.power.filter(p => connected(who(p.member) || {}));  // only who is connected
  const dev = info.dev ? devSection(info) : '';
  attentionPrefs = info.attention || attentionPrefs;
  // Left column of groups, right side shows one group (2026-11-17: the one long page took endless scrolling).
  // Every group stays in the page, only hidden, so the wiring below finds all its buttons whichever group is showing.
  // A panel plugin that is on gets its own group (interface v4 section 5.1); a dot until the user grants it.
  const panels = info.plugins.filter(p => p.panel && p.panel_state !== 'hidden');
  const tabs = [['general', '常用'], ['members', '成员'], ['addons', '技能和插件'],
    ...panels.map(p => ['panel:' + p.id, panelTitle(p) +(p.panel_state === 'need_grant' ? '<span class="panel-dot" title="还没授权"></span>' : '')]),
    ['inventory', '清单'], ['memory', '记忆和备份'], ['about', '关于']]
    .concat(info.dev ? [['dev', '开发者']] : []);
  if (!tabs.some(([k]) => k === settingsTab)) settingsTab = 'general';
  const tab = key => `data-set-tab="${key}"${key === settingsTab ? '' : ' hidden'}`;
  // Plugins on this computer and services on the web are listed apart, each with its count (2026-11-19: the user
  // could not tell how many were added, and a paid service needs to stand out).
  const webPlugins = info.plugins.filter(p => p.url), ownPlugins = info.plugins.filter(p => !p.url);
  // Skills, plugins and web services are three tabs, each name with its count (2026-11-19: the user wanted to
  // switch between them by clicking rather than scroll one long list).
  const ticked = list => list.length ? `<p class="muted">一共 ${list.length} 个，勾上 ${list.filter(p => p.old || p.state === 'on').length} 个。</p>` : '';
  const addonTabs = [['skills', '技能', info.skills], ['plugins', '插件', ownPlugins], ['web', 'API 服务', webPlugins]];
  const addonTab = key => `data-addon-tab="${key}"${key === addonsTab ? '' : ' hidden'}`;
  // Names, descriptions, tools and skill text are what their authors wrote: as written in English too (GPT 11-20).
  const byWhom = x => x.builtin && !x.plugin ? '<span>（自带）</span>' : x.author ? `<span>（</span>${asWritten(label(x.author))}<span> 写的）</span>` : '';
  const addonCopy = item => item.builtin && !item.plugin ? '' : ' data-i18n-skip';
  // A persona brings her own words but no model: which member lends it is the user's pick (2026-11-22). A card made
  // for another program has none, so without this she would sit in the life area unable to say anything.
  const personaModels = [...info.builtin, ...info.added].map(m => ({ id: m.id, label: m.label }));
  const companionFeatures = info.companion_features || {};
  const reach = info.companion_reach || {};
  const companionSearch = info.companion_web_search || {};
  const companionPersonas = ownPlugins.filter(p => p.type === 'persona' && p.state === 'on' && !p.problem);
  const companionAdvancedOpen = !$('modal').hidden && $('companionAdvanced')?.open;
  const companionSwitches = [['topics', '话题池'], ['self_life', '自己的生活'], ['stickers', '表情包'], ['sticker_auto_tags', '用成员模型给表情打标签（计入模型用量）'], ['diary', '日记'], ['instant_reply', '单聊回复一次发完'], ['typing_typos', '偶尔打错字再补一句'], ['online_material', '联网找公开话题和表情']];
  const companionSwitch = (key, title) => `<label><input type="checkbox" data-companion-feature="${key}"
    ${companionFeatures[key] ? 'checked' : ''} ${!companionFeatures.enabled || !(key in companionFeatures) ? 'disabled' : ''}>
    <span>${title}</span>${key in companionFeatures ? '' : ' <span>（待接入）</span>'}</label>`;
  const pluginRow = p => p.old ? `<div class="review-item"><b data-i18n-skip>${esc(p.name)}</b> · <span>${esc(p.kind)}</span><span>（来自旧的设置文件）· 在用</span>
      <div class="muted">${p.description ? `${asWritten(p.description)}<br>` : ''}这一条写在旧的设置文件里，一直在用，这里还关不掉。移到插件里以后，就能在这里勾上、取消勾；旧文件原样留着。</div>
      <div class="row"><button class="ghost" data-plugin-adopt="${esc(p.id)}">移到插件里</button></div></div>`
    : `<div class="review-item"><label><input type="checkbox" data-plugin-tick="${esc(p.id)}" ${p.state === 'on' ? 'checked' : ''}> <b${addonCopy(p)}>${esc(p.name)}</b></label> · <span>${esc(p.kind)}</span>${p.paid ? ' <span class="add-tag">收费</span>' : ''}${byWhom(p)}
      ${p.problem ? '<span> · 有问题</span>' : p.changed ? '<span> · 改过了</span>' : ''}<div class="muted clamp" data-clamp${addonCopy(p)}>${esc(p.description)}</div>${p.problem ? `<div class="muted">${esc(p.problem)}</div>` : ''}
      ${(p.keys || []).map(k => `<div class="row">${asWritten(k.label)}<span>：</span><span>${k.filled ? '已填' : '还没填'}</span>
        <input type="password" autocomplete="off" data-plugin-key="${esc(p.id)}" data-key-name="${esc(k.name)}" placeholder="${esc(k.hint || '粘贴密钥')}"${k.hint ? ' data-i18n-skip' : ''}>
        <button class="ghost" data-plugin-key-save="${esc(p.id)}" data-key-name="${esc(k.name)}">${k.filled ? '换一个' : '保存'}</button>
        ${k.filled ? `<button class="ghost" data-plugin-key-clear="${esc(p.id)}" data-key-name="${esc(k.name)}">清除</button>` : ''}</div>`).join('')}
      ${(p.keys || []).some(k => !k.filled) ? '<div class="muted">密钥填好以前，这个插件先不启动。密钥和成员的密钥存在一起，加密保存，只交给这个插件。</div>' : ''}
      ${p.type === 'mcp' && info.skill_spaces.length ? `<div class="row">哪些空间能用：${info.skill_spaces.map(s => `<label data-i18n-skip><input type="checkbox" data-plugin-space="${esc(p.id)}" value="${esc(s.id)}" ${!p.spaces || p.spaces.includes(s.id) ? 'checked' : ''}> ${esc(s.name)}</label>`).join(' ')}</div>` : ''}
      ${p.type === 'mcp' && p.tools ? `<details data-plugin-tools="${esc(p.id)}" ${openToolLists.has(p.id) ? 'open' : ''}><summary>里面的工具：留了 ${p.tools.filter(t => !p.picked || p.picked.includes(t.name)).length} / ${p.tools.length} 样</summary><div class="muted">只勾你想给成员用的；一样都不勾，这个插件就不启动。</div>${p.tools.map(t => `<div><label title="${esc(t.description)}" data-i18n-skip><input type="checkbox" data-plugin-tool="${esc(p.id)}" value="${esc(t.name)}" ${!p.picked || p.picked.includes(t.name) ? 'checked' : ''}> ${esc(t.name)}</label> <span class="muted" data-i18n-skip>${esc(t.description)}</span></div>`).join('')}</details>`
        : p.type === 'mcp' && p.state === 'on' && !p.problem ? `<div class="row"><button class="ghost" data-plugin-look="${esc(p.id)}">看看里面有哪些工具</button></div>` : ''}
      <div class="row">${p.type === 'persona' ? `<button class="ghost" data-persona="${esc(p.id)}">编辑人设</button>` : ''}
      ${p.type === 'persona' && !p.builtin && personaModels.length ?`<span>用谁的模型</span><select data-persona-model="${esc(p.id)}">${personaModels.map(m => `<option value="${esc(m.id)}" ${p.model === m.id ? 'selected' : ''}>${esc(m.label)}</option>`).join('')}${p.model ? '' : '<option value="" selected>（还没选，她暂时不能说话）</option>'}</select>` : ''}
      ${p.type === 'persona' && p.state === 'on' ? `<label title="默认只在陪伴区。打开后她也在工作群里，只聊天、不改文件；她还是她，带着自己的记忆来，说什么由她自己判断"><input type="checkbox" data-joins="${esc(p.id)}" ${info.joins_work.includes(p.id) ? 'checked' : ''}> 也加入工作群</label>` : ''}
      ${p.id === 'chat-import' && p.builtin && p.state === 'on' && !p.problem && !S.life ? '<button class="ghost" id="openWorkChatImport">导入工作聊天</button>' : ''}
      ${p.id === 'chat-import' && p.builtin && p.state === 'on' && !p.problem && (!S.life || S.space.life === 'single')
        ? '<button class="ghost" id="openImportAssistant">让 AI 帮忙导入</button>' : ''}
      ${p.builtin ? '' : `<button class="ghost" data-plugin-del="${esc(p.id)}" data-name="${esc(p.name)}">删除</button>`}</div>
      ${p.builtin && p.leftover ? `<div class="row"><span class="muted">现在软件自带这个插件，你以前装的那份还留在插件文件夹里，已经不用了。</span><button class="ghost" data-plugin-clear="${esc(p.id)}" data-copy="${esc(p.leftover)}" data-name="${esc(p.name)}">清掉旧副本</button></div>` : ''}</div>`;
  return dialog(`<h2>设置</h2><div class="set-body"><nav class="set-nav">${tabs.map(([k, t]) => `<button class="set-nav-item${k === settingsTab ? ' on' : ''}" data-set-nav="${k}">${t}</button>`).join('')}</nav>
    <div class="set-pane"><section ${tab('general')}>
    <h3 data-i18n-skip>界面语言 / Language</h3><div class="row"><select id="uiLanguage" data-i18n-skip>
      ${[['auto', '跟随系统 / System'], ['zh', '中文'], ['en', 'English']].map(([k, t]) => `<option value="${k}" ${(attentionPrefs.language || 'auto') === k ? 'selected' : ''}>${t}</option>`).join('')}
    </select></div>
    <h3>外观</h3><div class="row"><select id="uiTheme">
      ${[['dark', '深色'], ['light', '浅色'], ['auto', '跟随系统']].map(([k, t]) => `<option value="${k}" ${(attentionPrefs.theme || panelTheme()) === k ? 'selected' : ''}>${t}</option>`).join('')}
    </select></div>
    <h3>自动睡眠</h3>
    <div class="row"><label><input type="checkbox" id="keepAwakeAC" aria-describedby="keepAwakeHint" ${attentionPrefs.keep_awake_ac !== false ? 'checked' : ''}> 成员工作时防止电脑自动睡眠</label></div>
    <p class="muted" id="keepAwakeHint">仅在接通电源时生效。屏幕仍可自动熄灭，你也可以手动让电脑睡眠。任务结束或只等你确认时，恢复原来的睡眠设置。</p>
    <div id="settingsVoice"><h3>陪伴语音</h3>
    <p class="muted">语音功能还在测试中，效果还不完美：偶尔会念错字，音色也未必和你想的一样。</p>
    <div class="row"><label><input type="checkbox" id="voiceEnabled" disabled> 语音回复</label>
      <label>音色 <select id="voiceSelection" disabled></select></label>
      <button type="button" class="ghost" id="voiceSave" disabled>保存语音设置</button></div>
    <p class="muted">未设置专属音色的陪伴单聊共用默认音色。录音在本机识别，转写文字会发给当前成员并进入聊天记录和记忆。</p>
    <p class="muted" id="voiceComponents" role="status"></p>
    <p class="muted" id="voiceInstallHelp" hidden>要使用语音回复或声音克隆，请关闭 Leswi，重新运行安装程序并勾选 Qwen3-TTS。</p>
    ${tuningPanel('voiceTuning', '当前陪伴的调音', '保存调音')}</div>
    <h3>离开窗口时的提醒</h3><p class="muted">只有你没在看窗口时才提醒：成员回复或结束、卡片等你决定、发布结果、反复卡住。任务栏闪烁不抢走焦点，回到窗口就停止。</p>
    <div class="row"><label><input type="checkbox" id="attentionSound" ${attentionPrefs.sound ? 'checked' : ''}> 简短提示音</label>
      <label><input type="checkbox" id="attentionPopup" ${attentionPrefs.popup ? 'checked' : ''}> 系统通知弹窗</label></div>
    <p class="muted" id="attentionPermission">${esc(attentionPermission())}</p>
    <div class="row"><button class="ghost" id="attentionAllow">允许系统通知</button></div>
    <div class="row"><label><input type="checkbox" id="devMode" ${info.dev ? 'checked' : ''}> 开发者模式（显示内部过程，仅供调试；普通用户请保持关闭）</label></div>
    <h3>常驻约定</h3><p class="muted">每一轮都会带给所有成员的约定，一行一条。写你希望她们一直记着的事；不写也可以。</p>
    <textarea id="standingText" style="width:100%;height:120px" placeholder="一行一条">${esc(info.standing.map(s => s.text).join('\n'))}</textarea>
    <div class="row"><button class="ghost" id="saveStanding">保存常驻约定</button></div>
    </section><section ${tab('members')}>
    <h3>已接入的成员</h3>${live.length ? `<div class="brand-grid">${live.join('')}</div>` : '<p class="muted">还没有接入任何成员，从下面选一个。</p>'}
    <h3>添加成员</h3><p class="muted">点名字接入。Codex、Claude、GPT 可以用你自己的订阅账号登录，也可以填 API 密钥；其他的填那家的 API 密钥，按用量向那家付费。密钥只保存在这台电脑上并加密。
      接入的成员都能在聊天时看你绑定的项目，你说"开始制作"时也能改项目文件。添加或删除 API 成员后，重新打开软件生效。</p>
    <div class="brand-grid">${toAdd.join('')}</div>
    <h3>自带的成员</h3><p class="muted">没有这家的订阅、用不上的，可以取消勾，它就不在成员栏里，也不会去检查登录。说过的话和记忆都留着，再勾上就回来。重新打开软件生效。</p>
    <div class="row">${info.builtin.map(b => `<label data-i18n-skip><input type="checkbox" data-builtin="${esc(b.id)}" ${b.hidden ? '' : 'checked'}> ${esc(b.label)}</label>`).join(' ')}</div>
    <h3>最大权限（每轮生效）</h3><p class="muted">打开后，这个成员每轮都能运行命令、跑测试、改文件，不用确认；改前自动存档，文件冲突时排队。关闭后维持原有权限。
      它能动的就不只是项目了：项目改坏了能在"改动列表"里退回，项目以外的东西退不回来；它也有能力读到这台电脑上的密钥和记忆。</p>
    ${power.map(p => `<div class="row">${asWritten(p.label)}：<label><input type="checkbox" data-power="${esc(p.member)}" ${p.on ? 'checked' : ''}> 每轮给最大权限</label></div>`).join('')}
    ${power.some(p => p.member === 'codex') ?'<p class="muted">Codex 不勾时，她要改文件得先等你点同意；点了同意以后她仍是完全访问，因为她在 Windows 上的受限模式会改坏项目文件夹的权限。</p>' : ''}
    <h3>名字</h3><p class="muted">平时直接在聊天里说就行，比如"干脆我叫你小克吧""以后叫你 cc"，它愿意的话自己就记下、改好。
      这里是看和改回来的地方：名字留空就恢复原名，昵称用逗号隔开。叫它的时候新名字、昵称和原来的名字都认；输入框里打 @ 也能直接挑人。</p>
    ${info.names.map(n => `<div class="row name-row">${avatar(n.member, 24)}<span class="muted" style="min-width:72px" data-i18n-skip>${esc(n.original)}</span>
      <input data-name="${esc(n.member)}" value="${n.label === n.original ? '' : esc(n.label)}" placeholder="名字（留空用原名）" maxlength="12">
      <input data-nicks="${esc(n.member)}" value="${esc(n.nicks.join('，'))}" placeholder="昵称，用逗号隔开">
      <button class="ghost" data-save-name="${esc(n.member)}">保存</button></div>`).join('')}
    <h3>头像</h3><p class="muted">每个成员都有自己的角色头像。新加的成员会先有一个简笔角色，点"让 Codex 画一个"可以画成同一套画风（用你的 ChatGPT 套餐额度，约一两分钟）。也可以换成你自己的图片（PNG 或 JPG）。</p>
    <div class="avatars">${S.avatar_members.map(m => `<div class="avatar-row">${avatar(m.id, 40)}${asWritten(m.label)}
      <button class="ghost" data-avatar="${m.id}">更换头像…</button><button class="ghost" data-draw="${m.id}" title="用 Codex 的生图功能（你的 ChatGPT 套餐），画风和其他角色统一">让 Codex 画一个</button>${m.custom_avatar ? `<button class="ghost" data-avatar-reset="${m.id}">恢复默认</button>` : ''}</div>`).join('')}</div>
    <input type="file" id="avatarFile" accept="image/png,image/jpeg" hidden>
    </section><section ${tab('about')}>
    <h3>版本</h3><p class="muted">${esc(version)}</p>
    ${info.app_updates ? `<div class="row"><button class="ghost" id="appUpdateCheck">检查 Leswi 更新</button>
      <button class="ghost" id="appUpdateDownload"${appUpdateVersion ? '' : ' hidden'}>查看下载页</button>
      <span class="muted" id="appUpdateStatus" role="status"></span></div>` : ''}
    <h3>AI 更新</h3><p class="muted">Leswi 会在打开后和之后每隔 6 小时，检查 Codex、Claude 的工具和各成员的模型有没有更新。空闲时会自动更新当前使用的 Codex 标准独立安装，失败会提示并在下次重试。其他安装暂不自动更新。有更新就做一次小体检；
      ${info.watch.repairs ? '如果坏了，会立刻派另一个成员修改 Leswi 的源码，测试通过后自动发布新版本，并在对话里告诉你。' : '如果坏了，会在对话里提示你等 Leswi 的新版本。'}
      <span>现在记录的：</span>${Object.entries(info.watch.state).map(([m, v]) => asWritten(label(m)) + ' '
        + ([v.tool && '<span>工具 </span>' + asWritten(v.tool), v.model && '<span>模型 </span>' + asWritten(v.model)].filter(Boolean).join('<span>，</span>') || '—')).join('<span>；</span>') || '<span>还没检查过</span>'}</p>
    <div class="row"><button class="ghost" id="watchNow">立即检查更新</button></div>
    </section><section ${tab('addons')}>
    <h3>添加技能或插件</h3>${addArea()}
    <div class="addon-tabs">${addonTabs.map(([k, t, list]) => `<button class="addon-tab${k === addonsTab ? ' on' : ''}" data-addon-nav="${k}">${t}<span class="addon-count">${list.length}</span></button>`).join('')}</div>
    <div ${addonTab('skills')}>${ticked(info.skills)}<p class="muted">技能放在 Leswi 里，所有成员共用，换了模型也还在。勾上就能用，不勾就不用。成员写的新技能，第一次勾的时候会先告诉你它教什么；改过的会自动取消勾，再勾时再说一次。
      Leswi 不会自己运行技能里的脚本；要花你额度的（比如画图），成员会先问你。</p>
    ${info.skills.map(s => `<div class="review-item">${s.plugin ? '' : `<label><input type="checkbox" data-skill-tick="${esc(s.id)}" ${s.state === 'on' ? 'checked' : ''}> `}<b${addonCopy(s)}>${esc(s.name)}</b>${s.plugin ? '' : '</label>'}${byWhom(s)}${s.changed ? '<span> · 改过了</span>' : ''}
        <div class="muted clamp" data-clamp${addonCopy(s)}>${esc(s.description)}</div>
        ${s.state === 'pending' ? `<details><summary>看完整内容</summary><div class="errors" data-i18n-skip>${esc(s.body)}</div></details>` : ''}
        ${s.prev ? `<details><summary>看改之前的样子</summary><div class="errors" data-i18n-skip>${esc(s.prev)}</div></details>` : ''}
        ${info.skill_spaces.length ? `<div class="row">哪些空间能用：${info.skill_spaces.map(p => `<label data-i18n-skip><input type="checkbox" data-skill-space="${esc(s.id)}" value="${esc(p.id)}" ${!s.spaces || s.spaces.includes(p.id) ? 'checked' : ''}> ${esc(p.name)}</label>`).join(' ')}</div>` : ''}
        ${s.plugin ? '<div class="muted">随插件提供，插件勾上时就有</div>' : s.builtin ? '' : `<div class="row"><button class="ghost" data-skill-del="${esc(s.id)}" data-name="${esc(s.name)}">删除</button></div>`}</div>`).join('') || '<p class="muted">还没有技能。</p>'}
    </div><div ${addonTab('plugins')}>${ticked(ownPlugins)}<p class="muted">插件是接进 Leswi 的程序：画图方式、新的 AI 成员、陪伴人设，还有给成员用的工具（比如网页搜索）。勾上就能用，不勾就不用。插件会在这台电脑上运行，所以你自己放进来的、或成员写的插件，第一次勾的时候会先说清楚它做什么、碰什么；改过的会自动取消勾，再勾时再说一次。</p>
    ${S.space.life === 'single' ? `<div id="lifeImportCards" data-space="${esc(space)}"></div>` : ''}
    ${ownPlugins.some(p => p.type === 'persona') ? `<div class="review-item">
      <label><input type="checkbox" data-companion-feature="enabled" ${companionFeatures.enabled ? 'checked' : ''}> <b>陪伴功能</b></label>
      <div class="muted">控制陪伴的附加功能，聊天和记录可继续使用。</div>
      <div class="row">${companionSwitch('proactive', '主动找你')}
        <label>联系频率 <select id="companionFrequency" ${!companionFeatures.enabled || !companionFeatures.proactive ? 'disabled' : ''}>
        ${[['less', '少一点'], ['normal', '平常'], ['more', '多一点']].map(([key, title]) => `<option value="${key}" ${(reach.frequency || 'normal') === key ? 'selected' : ''}>${title}</option>`).join('')}
      </select></label><label><input type="checkbox" id="companionQuiet" ${reach.quiet === true ? 'checked' : ''}
        ${!companionFeatures.enabled || !companionFeatures.proactive ? 'disabled' : ''}> 23:00–08:00 安静时段</label></div>
      ${companionPersonas.map(p => `<div class="row">
        ${asWritten(p.name)}${p.relationship_stage ? ` <span class="muted">${esc(p.relationship_stage)}</span>` : ''}<label>关系起点 <select data-companion-relation="${esc(p.id)}">
        ${[['', '不设'], ['朋友', '朋友'], ['恋人', '恋人'], ['家人', '家人'], ['导师', '导师']].map(([key, title]) =>
          `<option value="${key}" ${(p.relationship || '') === key ? 'selected' : ''}>${title}</option>`).join('')}
        </select></label><button class="ghost" data-companion-diary="${esc(p.id)}">看日记</button>
        ${S.space.life === 'single' && S.members.some(m => m.id === p.id) ? `<button class="ghost" data-companion-photos="${esc(p.id)}">她的照片</button>` : ''}
        <button class="ghost" data-companion-import="${esc(p.id)}" data-name="${esc(p.name)}">导入聊天记录</button></div>`).join('')}
      <details class="fold" id="companionAdvanced"${companionAdvancedOpen ? ' open' : ''}>
        <summary>更多陪伴设置</summary>
        <div class="row">${companionSwitches.map(([key, title]) => companionSwitch(key, title)).join('')}</div>
        <div class="muted">勾选「单聊回复一次发完」后，会跳过合并连发消息的等待，回复生成后一次发完。</div>
        <div class="muted">开启联网后，陪伴成员可以自行查找公开话题和表情，搜索词会发送给配置的搜索服务；表情搜索使用斗图啦或 Wikimedia Commons。</div>
        <div class="row"><label>SearXNG 地址 <input id="companionSearchEndpoint" placeholder="留空使用必应新闻" value="${esc(companionSearch.endpoint || '')}"></label>
          <label>每日搜索次数 <input id="companionSearchLimit" type="number" min="0" max="500" value="${esc(companionSearch.limit ?? 20)}"></label>
          <button id="saveCompanionSearch" type="button" class="ghost">保存搜索设置</button></div>
        ${companionPersonas.map(p => `<div class="row">${asWritten(p.name)}
          <button class="ghost" data-companion-sticker-tags="${esc(p.id)}">编辑表情标签</button></div>`).join('')}
      </details>
    </div>` : ''}
    ${ownPlugins.map(pluginRow).join('') || '<p class="muted">还没有插件。</p>'}
    </div><div ${addonTab('web')}>${ticked(webPlugins)}<p class="muted">接在网上的服务，用的是那家的账号和密钥，大多按次收费。标了「收费」的，成员只在你明说要用时才用。</p>
    ${webPlugins.map(pluginRow).join('') || '<p class="muted">还没有接网上的服务。</p>'}
    <div class="row"><button class="ghost" data-web-add>接网上的服务</button></div></div>
    <div class="row">${info.drawers.length ? `默认谁来画：<select id="defaultDrawer">${info.drawers.map(d => `<option value="${esc(d.id)}" ${d.id === info.default_drawer ? 'selected' : ''} data-i18n-skip>${esc(d.label)}</option>`).join('')}</select>` : '现在没有能画图的成员或插件。'}</div>
    </section>${panels.map(p => `<section ${tab('panel:' + p.id)}>${p.panel_state === 'need_grant'
      ? `<h3>${panelTitle(p)}</h3><p>打开这个面板前，先看它会拿到什么：</p><ul>${p.panel.data.map(d => `<li>${esc(d)}</li>`).join('')}</ul>
        <p class="panel-risk">${esc(p.panel.risk)}</p>
        <p class="muted">授权给整个插件，不分空间。插件的文件一改，授权就作废，要重新同意。之后随时可以在面板上方撤回。</p>
        <div class="row"><button class="primary" data-panel-grant="${esc(p.id)}">同意并打开</button></div>`
      : `<div class="row panel-head"><b>${panelTitle(p)}</b><button class="ghost" data-panel-revoke="${esc(p.id)}">撤回授权</button></div>
        <div class="panel-box" data-panel-box="${esc(p.id)}"></div>`}</section>`).join('')}<section ${tab('inventory')}>
    <p class="muted">按当前空间、设置和最近一次检查显示。</p>
    ${settingsInventory(info.inventory || {})}
    </section><section ${tab('memory')}>
    <div class="row"><button class="ghost" id="memoryOwnership">旧记忆待认领</button></div>
    ${info.companion_test ? '<h3>陪伴测试副本</h3><button class="ghost" id="resetCompanionTest">清除测试资料</button>' : ''}
    ${info.backups ? `<h3>恢复记忆</h3><p class="muted">Leswi 会自己备份记忆：每次升级到新版本之前。改坏了一大片时，可以整个退回到下面某个时间点；
      之后说过的话不会丢，只是记忆退回去。恢复在下次打开 Leswi 时进行，恢复之前的样子也会先备份一份。</p>`
      + (info.backups.pending ? `<div class="review-item">已经选好恢复到「${esc((info.backups.items.find(b => b.id === info.backups.pending) || {}).label || info.backups.pending)}」，在托盘里退出 Leswi 再打开就会恢复。
          <div class="row"><button class="ghost" id="backupCancel">不恢复了</button></div></div>` : '')
      + (info.backups.items.length ? `<details class="fold"><summary>${info.backups.items.length} 个可以恢复的时间点</summary>`
        + info.backups.items.map(b => `<div class="review-item">${esc(b.label)}<div class="muted" data-i18n-skip>${esc(b.spaces.join('、'))}</div>
          <div class="row"><button class="ghost" data-backup="${esc(b.id)}" data-label="${esc(b.label)}">恢复到这里</button></div></div>`).join('') + '</details>'
        : '<p class="muted">还没有备份，升级之前会自动备份。</p>') : ''}
    <h3>画廊</h3><p class="muted">画出来的图放在画廊里，不放进记忆。每张保留原图 30 天，到期前提醒你，之后只留缩略图（文字记录一直都在）。收藏的不会清理。
      现在 ${info.gallery.count} 张，占 ${(info.gallery.usage / 1048576).toFixed(1)} MB，上限 ${info.gallery.cap} MB。</p>
    <div class="row"><button class="ghost" id="galleryClean" title="没收藏、没定稿的图只留缩略图">立即清理草稿</button></div>
    <h3>带到另一台电脑</h3><p class="muted">聊天和记忆保存在这台电脑上（目前没有加密）。要带到另一台电脑，用导出：会用你设的口令加密成一个文件，在新电脑上用同一个口令导入。口令忘了就再也打不开，没有任何找回办法。</p>
    <p class="muted"><b>全部导出</b>：所有空间（包括陪伴区）、聊天里发过的文件和表情包、陪伴人设和她的表情包、技能、头像、API 成员（不含密钥）、固定的模型版本，一次带走。登录和密钥不会带走，到新电脑上重新登录、重新填。</p>
    <div class="row"><button class="ghost" id="exportAllBtn">全部导出…</button><button class="ghost" id="importAllBtn">全部导入…</button></div>
    <div class="row"><button class="ghost" id="exportBtn">只导出当前空间…</button><button class="ghost" id="importBtn">导入到当前空间…</button></div>
    </section>${info.dev ? `<section ${tab('dev')}>${dev}</section>` : ''}</div></div>
    <div class="actions"><button class="primary" data-close>完成</button></div>`, close => {
      $('dialog').classList.add('settings');
      $('dialog').dataset.settingsSpace = space;
      window.VoiceUI?.setup($('settingsVoice'), space);
      // Every change redraws the whole page: keep it where the user was (2026-11-17: ticking a box jumped to the top).
      const box = $('dialog').querySelector('.set-pane');
      if (settingsTop !== null) box.scrollTop = settingsTop;
      box.onscroll = () => { settingsTop = box.scrollTop; };
      // A long description shows two lines; only one that is cut off can be clicked open (and closed again).
      // Hidden groups have no size yet, so this runs again when a group is shown.
      const clampLong = () => $('dialog').querySelectorAll('[data-clamp]:not([data-clamp-seen])').forEach(d => {
        if (!d.offsetParent) return;
        d.dataset.clampSeen = '';
        if (d.scrollHeight <= d.clientHeight + 1) return;
        d.classList.add('more'); d.title = '点一下看全文';
        d.onclick = () => { d.classList.toggle('open'); d.title = d.classList.contains('open') ? '点一下收起' : '点一下看全文'; };
      });
      $('dialog').querySelectorAll('[data-set-nav]').forEach(b => b.onclick = () => {
        settingsTab = b.dataset.setNav; settingsTop = 0; box.scrollTop = 0;
        $('dialog').querySelectorAll('[data-set-nav]').forEach(x => x.classList.toggle('on', x === b));
        $('dialog').querySelectorAll('[data-set-tab]').forEach(s => { s.hidden = s.dataset.setTab !== settingsTab; });
        clampLong();
        if (settingsTab.startsWith('panel:')) panelMount(settingsTab.slice(6), space, info.version);
        else panelTeardown('closed');
      });
      // Panels: the frame goes with the page, so closing the page says goodbye to the panel first (section 5.3).
      $('dialog').querySelectorAll('[data-close]').forEach(b => b.onclick = () => panelTeardown('closed').then(close));
      $('dialog').querySelectorAll('[data-panel-grant]').forEach(b => b.onclick = async () => {
        try { await act('panel_grant', { id: b.dataset.panelGrant }); } catch (e) { toast(e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-panel-revoke]').forEach(b => b.onclick = async () => {
        const instance = panelView && panelView.instance;
        await panelTeardown('revoked');
        try { await act('panel_revoke', { id: b.dataset.panelRevoke, instance }); } catch (e) { toast(e.message); }
        openSettings();
      });
      if (settingsTab.startsWith('panel:')) panelMount(settingsTab.slice(6), space, info.version);
      $('dialog').querySelectorAll('[data-addon-nav]').forEach(b => b.onclick = () => {
        addonsTab = b.dataset.addonNav;
        $('dialog').querySelectorAll('[data-addon-nav]').forEach(x => x.classList.toggle('on', x === b));
        $('dialog').querySelectorAll('[data-addon-tab]').forEach(s => { s.hidden = s.dataset.addonTab !== addonsTab; });
        clampLong();
      });
      let avatarFor = null;
      $('dialog').querySelectorAll('[data-avatar]').forEach(b => b.onclick = () => { avatarFor = b.dataset.avatar; $('avatarFile').click(); });
      $('avatarFile').onchange = async e => {
        const file = e.target.files[0]; if (!file || !avatarFor) return;
        try {
          await uploadMemberAvatar(avatarFor, file, space);
          await refresh(); openSettings();
        } catch (err) { toast('头像没换成：' + err.message); }
      };
      $('dialog').querySelectorAll('[data-draw]').forEach(b => b.onclick = async () => {
        const m = S.avatar_members.find(x => x.id === b.dataset.draw);
        const description = await ask(`给 ${m.label} 画头像`, '想要什么样的角色？比如性格、发色、发饰。留空就让 Codex 自己设计。');
        if (description === null) return openSettings();
        await act('avatar_draw', { member: m.id, description }); $('modal').hidden = true;
      });
      $('dialog').querySelectorAll('[data-avatar-reset]').forEach(b => b.onclick = async () => { await act('avatar_reset', { member: b.dataset.avatarReset }); await refresh(); openSettings(); });
      $('attentionAllow').onclick = allowAttention;
      $('uiLanguage').onchange = async e => {
        const select = e.target, was = attentionPrefs.language || 'auto';
        select.disabled = true;
        try { attentionPrefs = await act('attention_settings', {language: select.value, system_language: window.I18N?.system()}); window.I18N?.set(attentionPrefs.language); panelTitlesFollow(); }
        catch (err) { select.value = was; toast(err.message); }
        finally { select.disabled = false; }
      };
      $('uiTheme').onchange = async e => {
        const select = e.target, was = attentionPrefs.theme || panelTheme();
        select.disabled = true;
        applyTheme(select.value);  // show it at once; put it back if saving fails
        try {
          attentionPrefs = await act('attention_settings', {theme: select.value});
          applyTheme(attentionPrefs.theme);
          if (!window.chrome?.webview) toast('标题栏颜色会在退出 Leswi 再打开后更新。');
        }
        catch (err) { select.value = was; applyTheme(was); toast(err.message); }
        finally { select.disabled = false; }
      };
  for (const [id, key] of [['attentionSound', 'sound'], ['attentionPopup', 'popup'], ['keepAwakeAC', 'keep_awake_ac']]) {
    $(id).onchange = async e => {
      const checkbox = e.target, on = checkbox.checked;
      checkbox.disabled = true;
      try {
        attentionPrefs = await act('attention_settings', {[key]: on});
        if (!attentionPrefs.popup) { attentionPopup?.close(); attentionPopup = null; $('attentionInvite')?.remove(); }
        if (key === 'popup' && on) $('attentionPermission').textContent = attentionPermission();
      } catch (err) { checkbox.checked = !on; toast(err.message); }
      finally { checkbox.disabled = false; }
    };
  }
  $('devMode').onchange = async e => { await act('dev', { on: e.target.checked }); close(); await refresh(); openSettings(); };
      $('dialog').querySelectorAll('[data-key]').forEach(b => b.onclick = async () => {
        const p = info.presets.find(x => x.id === b.dataset.key);  // GPT or Claude by key: through her own card (openConnect)
        try { if (await addPreset(p)) toast(`${p.label} 已接上，重新打开软件后生效。`); }
        catch (e) { toast('没有添加：' + e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-power]').forEach(b => b.onchange = async () => {
        const who = label(b.dataset.power);
        if (b.checked && !await confirmBox('给最大权限', `${who} 每轮都可以不经确认运行命令、上网、改文件；改前自动存档，文件冲突时排队。\n项目以外的改动退不回来，它也有能力读到这台电脑上的密钥和记忆。\n确定打开吗？`)) return openSettings();
        try { await act('power', { member: b.dataset.power, on: b.checked }); toast(b.checked ? `${who} 每轮都有最大权限了。` : `${who} 动手时恢复成只改文件。`); } catch (e) { toast(e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-rekey]').forEach(b => b.onclick = async () => {
        try { await replaceMemberKey(b.dataset.rekey, b.dataset.name); } catch (e) { toast('没有保存：' + e.message); }
        openSettings();
      });
      $('addCustom').onclick = async () => {
        try { const name = await addCustomMember(); if (name) toast(`${name} 已添加，重新打开软件后它会出现在成员里。`); }
        catch (e) { toast('没有添加：' + e.message); }
        openSettings();
      };
      $('dialog').querySelectorAll('[data-builtin]').forEach(b => b.onchange = async () => {
        try { await act('member', { do: 'hide', id: b.dataset.builtin, hidden: !b.checked }); toast('重新打开软件后生效。'); }
        catch (e) { toast('没改成：' + e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-remove]').forEach(b => b.onclick = async () => {
        if (await confirmBox('删除成员', `删除 ${b.dataset.name}，同时删掉保存的密钥吗？它说过的话和记忆不会删除。`)) await act('member', { do: 'remove', id: b.dataset.remove });
        openSettings();
      });
      $('dialog').querySelectorAll('[data-connect]').forEach(b => b.onclick = () => openConnect(who(b.dataset.connect), space));
      $('dialog').querySelectorAll('[data-unhide]').forEach(b => b.onclick = async () => {
        try { await act('member', { do: 'hide', id: b.dataset.unhide, hidden: false }); toast('已添加，重新打开软件后可连接。'); }
        catch (e) { toast('没改成：' + e.message); }
        openSettings();
      });
      $('exportBtn').onclick = async () => {
        const pass = await ask('导出', '设一个口令（至少 8 个字符）。忘了就再也打不开。', '', true);
        if (!pass) return openSettings();
        const again = await ask('导出', '再输入一次口令。', '', true);
        if (again !== pass) { toast('两次输入不一致。'); return openSettings(); }
        try { const r = await act('export', { passphrase: pass }); if (r.ok) toast(`已导出 ${r.counts.originals} 条原话、${r.counts.nodes} 章。请记住口令。`); }
        catch (e) { toast('没有导出：' + e.message); }
      };
      $('exportAllBtn').onclick = async () => {
        const pass = await ask('全部导出', '设一个口令（至少 8 个字符）。到新电脑上导入要用它；忘了就再也打不开。', '', true);
        if (!pass) return openSettings();
        const again = await ask('全部导出', '再输入一次口令。', '', true);
        if (again !== pass) { toast('两次输入不一致。'); return openSettings(); }
        try { const r = await act('export_all', { passphrase: pass }); if (r.ok) toast(`已导出 ${r.spaces} 个空间、${r.originals} 条原话、${r.nodes} 章。请记住口令。`); }
        catch (e) { toast('没有导出：' + e.message); }
      };
      $('importAllBtn').onclick = async () => {
        if (!await confirmBox('全部导入', '用导出文件里的全部内容换掉这台电脑现在的空间、陪伴人设和表情包。现在的不会删除，会整个挪进一个备份文件夹。登录和密钥不受影响。导入后需要重新打开软件。继续吗？')) return openSettings();
        const pass = await ask('全部导入', '输入导出时设的口令。', '', true);
        if (!pass) return;
        try { await act('import_all', { passphrase: pass }); } catch (e) { toast('没有导入：' + e.message); }
      };
      $('importBtn').onclick = async () => {
        if (!await confirmBox('导入', '导入会替换当前空间的记忆。当前的不会删除，会改名留作备份。导入后需要重新打开软件。继续吗？')) return openSettings();
        const pass = await ask('导入', '输入导出时设的口令。', '', true);
        if (!pass) return;
        try { await act('import', { passphrase: pass }); } catch (e) { toast('没有导入：' + e.message); }
      };
      $('watchNow').onclick = async () => { await act('watch_now'); toast('开始检查，有结果会在对话里告诉你。'); };
      if ($('appUpdateCheck')) {
        $('appUpdateCheck').onclick = e => checkAppUpdate(e.currentTarget);
        $('appUpdateDownload').onclick = () => openAppUpdate(true);
      }
      if ($('resetCompanionTest')) $('resetCompanionTest').onclick = async () => {
        if (!await confirmBox('清除测试资料', '将永久清除这个测试副本里的成员、聊天、档案、照片、记忆和备份，然后重新打开测试副本。确定清除吗？')) return openSettings();
        try { await act('reset_companion_test', {confirm: true}); toast('正在关闭测试副本并清理资料。'); }
        catch (e) { toast(e.message); }
      };
      $('galleryClean').onclick = async () => {
        if (!await confirmBox('清理画廊', '没收藏、也没定稿的图，原图都删掉，只留缩略图。继续吗？')) return openSettings();
        try {
          const r = await act('gallery', { do: 'clean' });
          toast(`清理了 ${r.dropped} 张原图，画廊现在 ${(r.usage / 1048576).toFixed(1)} MB。`);
        } catch (e) { toast(e.message); }
        openSettings();
      };
      if ($('saveFields')) $('saveFields').onclick = async () => {
        const values = {}; $('dialog').querySelectorAll('[data-field]').forEach(i => values[i.dataset.field] = i.value);
        try { await act('settings', { values }); toast('已保存，从下一轮开始生效。'); } catch (e) { toast('没有保存：' + e.message); }
      };
      // One tick per row (plan step 3): the first tick of a new or changed one says what it is first, the lines from Leswi.
      // Counted as settings still open from the question until the page is back (pageComing).
      const tick = async (b, item, action) => {
        pageComing++;
        const on = b.checked;
        const ticks = [...$('dialog').querySelectorAll('[data-skill-tick]:enabled, [data-plugin-tick]:enabled')];
        ticks.forEach(t => { t.disabled = true; });
        try {
          const needsConsent = on && item.explain;
          if (needsConsent && !await confirmBox(`勾上「${item.name}」`, item.explain, '确认，勾上', '先不用')) return await openSettings();
          const page = dialogTurn;
          const samePage = () => page === dialogTurn && turn === histSpaceTurn && (needsConsent || onSettings());
          let updated;
          try { updated = await act(action, { id: item.id, on }); }
          catch (e) { b.checked = !on; toast(e.message); }
          if (updated && action === 'plugin_state') refresh().catch(e => toast(e.message));
          if (samePage() && (updated || needsConsent)) await openSettings(false, null, updated);
        } finally { ticks.forEach(t => { t.disabled = false; }); pageComing--; }
      };
      $('dialog').querySelectorAll('[data-skill-tick]').forEach(b => b.onchange = () => tick(b, info.skills.find(s => s.id === b.dataset.skillTick), 'skill_state'));
      $('dialog').querySelectorAll('[data-plugin-tick]').forEach(b => b.onchange = () => tick(b, info.plugins.find(p => p.id === b.dataset.pluginTick && !p.old), 'plugin_state'));
      if ($('openWorkChatImport')) $('openWorkChatImport').onclick = () => openWorkChatImport(space, S.space.name);
      if ($('openImportAssistant')) $('openImportAssistant').onclick = () =>
        openImportAssistant(space, S.life ? 'life' : 'work').catch(e => toast(e.message));
      renderLifeImportCards();
      $('dialog').querySelectorAll('[data-companion-feature]').forEach(box => box.onchange = async () => {
        box.disabled = true;
        try { await act('companion_features', {name: box.dataset.companionFeature, on: box.checked}); }
        catch (e) { toast(e.message); }
        openSettings();
      });
      if ($('saveCompanionSearch')) $('saveCompanionSearch').onclick = async () => {
        const limit = $('companionSearchLimit').valueAsNumber;
        if (!Number.isInteger(limit) || limit < 0 || limit > 500) return toast('每日搜索次数须为 0–500 次。');
        try {
          await act('companion_web_search', {endpoint: $('companionSearchEndpoint').value, limit});
          openSettings();
        } catch (e) { toast(e.message); }
      };
      for (const [id, key, read] of [['companionFrequency', 'frequency', el => el.value], ['companionQuiet', 'quiet', el => el.checked]]) {
        const el = $(id);
        if (el) el.onchange = async () => {
          el.disabled = true;
          try { await act('companion_reach', {[key]: read(el)}); } catch (e) { toast(e.message); }
          openSettings();
        };
      }
      $('dialog').querySelectorAll('[data-companion-relation]').forEach(el => el.onchange = async () => {
        el.disabled = true;
        try { await act('companion_relation', {member: el.dataset.companionRelation, value: el.value}); }
        catch (e) { toast(e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-companion-sticker-tags]').forEach(button => button.onclick = async () => {
        const member = button.dataset.companionStickerTags;
        try {
          const {stickers} = await act('companion_sticker_tags', {member});
          if (!stickers.length) return toast('还没有表情包。');
          dialog(`<h2>编辑表情标签</h2><div id="stickerTagRows">${stickers.map(item => `<div class="row">
            <label><b data-i18n-skip>${esc(item.name)}</b> <input data-sticker-labels="${esc(item.name)}" value="${esc(item.tags.join('、'))}" placeholder="用顿号分隔标签"></label>
            <button class="ghost" type="button" data-sticker-tags-save>保存</button></div>`).join('')}</div>
            <button class="ghost" type="button" data-close>关闭</button>`, () => {
            $('stickerTagRows')?.querySelectorAll('[data-sticker-tags-save]').forEach(el => el.onclick = async () => {
              const input = el.closest('.row').querySelector('[data-sticker-labels]');
              try {
                const result = await act('companion_sticker_tags', {member, name: input.dataset.stickerLabels, tags: input.value});
                input.value = result.stickers.find(item => item.name === input.dataset.stickerLabels)?.tags.join('、') || '';
              } catch (e) { toast(e.message); }
            });
          });
        } catch (e) { toast(e.message); }
      });
      if ($('memoryOwnership')) $('memoryOwnership').onclick = () => openMemoryOwnership();
      $('dialog').querySelectorAll('[data-companion-diary]').forEach(b => b.onclick = async () => {
        const member = b.dataset.companionDiary;
        const diary = async before => {
          let got;
          try { got = await act('companion_diary', {member, ...(before ? {before} : {})}); }
          catch (e) { return toast(e.message); }
          dialog(`<h2><span data-i18n-skip>${esc(got.name)}</span> · 日记</h2>
            ${got.entries.map(row => `<details class="review-item"><summary>${esc(row.day)} · ${esc(row.space_name || '')}</summary><p style="white-space:pre-wrap" data-i18n-skip>${esc(row.body)}</p></details>`).join('') || '<p class="muted">还没有日记。</p>'}
            <div class="actions">${before ? '<button class="ghost" id="diaryNewest">回到最新</button>' : ''}
            ${got.before ? '<button class="ghost" id="diaryOlder">更早</button>' : ''}<button class="ghost" id="diaryBack">返回设置</button></div>`, () => {
            $('diaryBack').onclick = () => openSettings();
            if ($('diaryNewest')) $('diaryNewest').onclick = () => diary();
            if ($('diaryOlder')) $('diaryOlder').onclick = () => diary(got.before);
          });
        };
        await diary();
      });
      $('dialog').querySelectorAll('[data-companion-import]').forEach(b => {
        b.onclick = () => openChatImport(b.dataset.companionImport, b.dataset.name);
      });
      $('dialog').querySelectorAll('[data-companion-photos]').forEach(b => {
        b.onclick = () => openPhotoAlbum(b.dataset.companionPhotos, space).catch(e => toast(e.message));
      });
      for (const [attr, key, action] of [['data-skill-space', 'skillSpace', 'skill_spaces'], ['data-plugin-space', 'pluginSpace', 'plugin_spaces']]) {
        const boxes = [...$('dialog').querySelectorAll(`[${attr}]`)];
        boxes.forEach(b => b.onchange = async () => {
          const spaces = boxes.filter(x => x.dataset[key] === b.dataset[key] && x.checked).map(x => x.value);
          try { await act(action, { id: b.dataset[key], spaces }); } catch (e) { toast(e.message); }
          openSettings();
        });
      }
      $('dialog').querySelectorAll('[data-plugin-tools]').forEach(d => d.ontoggle = () => openToolLists[d.open ? 'add' : 'delete'](d.dataset.pluginTools));
      const toolBoxes = [...$('dialog').querySelectorAll('[data-plugin-tool]')];
      toolBoxes.forEach(b => b.onchange = async () => {
        const mine = toolBoxes.filter(x => x.dataset.pluginTool === b.dataset.pluginTool);
        const kept = mine.filter(x => x.checked).map(x => x.value);
        // all kept: back to "all of them", so tools a later version adds are not left out
        try { await act('plugin_tools', { id: b.dataset.pluginTool, tools: kept.length === mine.length ? null : kept }); } catch (e) { toast(e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-plugin-key-save], [data-plugin-key-clear]').forEach(b => b.onclick = async () => {
        const id = b.dataset.pluginKeySave || b.dataset.pluginKeyClear, name = b.dataset.keyName;
        const box = [...$('dialog').querySelectorAll('[data-plugin-key]')].find(x => x.dataset.pluginKey === id && x.dataset.keyName === name);
        const key = b.dataset.pluginKeySave ? box.value.trim() : '';
        if (b.dataset.pluginKeySave && !key) return toast('先把密钥粘到框里。');
        try { await act('plugin_key', { id, name, key }); toast(key ? '密钥存好了。' : '密钥清除了。'); } catch (e) { toast(e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-plugin-look]').forEach(b => b.onclick = async () => {
        b.disabled = true; b.textContent = '正在打开插件看一眼…';
        try { await act('plugin_look_inside', { id: b.dataset.pluginLook }); } catch (e) { toast(e.message); }
        openSettings();
      });
      if ($('saveStanding')) $('saveStanding').onclick = async () => {
        if (space !== S.space.id) return toast('这份约定属于刚才的空间，请切回去再保存。');
        const button = $('saveStanding');
        try { await act('standing', { space, texts: $('standingText').value.split('\n') }); }
        catch (e) { return toast(e.message); }
        toast('已保存，从下一轮起带给每个成员。');
        if (button === $('saveStanding') && space === S.space.id && !$('modal').hidden) openSettings();
      };
      $('dialog').querySelectorAll('[data-backup]').forEach(b => b.onclick = async () => {
        if (!await confirmBox('恢复记忆', `把所有空间的记忆退回到「${b.dataset.label}」？\n\n之后说过的话不会丢，只是记忆退回去。下次打开 Leswi 时进行，恢复之前的样子会先备份一份，选错了还能再恢复回来。`)) return openSettings();
        try { await act('backup_restore', { id: b.dataset.backup }); toast('好了，在托盘里退出 Leswi 再打开就会恢复。'); } catch (e) { toast(e.message); }
        openSettings();
      });
      if ($('backupCancel')) $('backupCancel').onclick = async () => {
        try { await act('backup_cancel', {}); toast('不恢复了。'); } catch (e) { toast(e.message); }
        openSettings();
      };
      $('dialog').querySelectorAll('[data-save-name]').forEach(b => b.onclick = async () => {
        const m = b.dataset.saveName;
        const name = $('dialog').querySelector(`[data-name="${m}"]`).value, nicks = $('dialog').querySelector(`[data-nicks="${m}"]`).value;
        try { await act('member_name', { member: m, name, nicks }); toast('名字已保存'); await refresh(); openSettings(); }
        catch (e) { toast(e.message); }
      });
      $('dialog').querySelectorAll('[data-joins]').forEach(b => b.onchange = async () => {
        try { await act('companion_work', { id: b.dataset.joins, on: b.checked }); toast(b.checked ? '她也会出现在工作群里（只聊天）。' : '她回到只在陪伴区。'); await refresh(); }
        catch (e) { toast(e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-persona-model]').forEach(s => s.onchange = async () => {
        try { await act('persona_model', { id: s.dataset.personaModel, model: s.value }); toast('已改，从她下一次回答起生效。'); await refresh(); }
        catch (e) { toast(e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-persona]').forEach(b => b.onclick = async () => {
        let got; try { got = await act('persona_get', { id: b.dataset.persona }); } catch (e) { return toast(e.message); }
        dialog(`<h2>${esc(got.name)} 是谁</h2>${got.relationship_stage ? `<p class="muted">${esc(got.relationship_stage)}</p>` : ''}<p class="muted">她的核心人格：性格、说话方式、和你的关系。每次都会带上；只有你在这里能改，聊天里谁说什么都改不了它。她还会随着和你相处慢慢变化，那部分记在她自己的经历里。</p>
          <div class="row"><label>照片画风 <select id="personaPhotoStyle">
            ${Object.entries({'': '未设置', ...personaPhotoStyles}).map(([value, name]) => `<option value="${value}" ${value === (got.appearance?.style || '') ? 'selected' : ''} ${value ? '' : 'disabled'}>${name}</option>`).join('')}
          </select></label><label>原作名称 <input id="personaPhotoWork" maxlength="100" value="${esc(got.appearance?.source_work || '')}" placeholder="原创角色和真人留空"></label></div>
          <textarea id="personaText" style="width:100%;height:340px">${esc(got.text)}</textarea>
          <p class="muted" id="personaCount"></p>
          <div class="actions"><button class="ghost" id="openPersonaSources">世界书和原著</button>
          ${got.biography || got.fiction?.original ? '<button class="ghost" id="openPersonaBiography">打开角色生平</button>' : ''}
          <button class="ghost" data-close>取消</button><button class="primary" id="personaSave">保存</button></div>`, close => {
            // A card from elsewhere is often longer than what reaches her each round: say so while it is open
            // (2026-11-22), never cut the file itself.
            const count = () => {
              const n = $('personaText').value.trim().length;
              $('personaCount').textContent = n > got.limit
                ? `已写 ${n} 字；每轮只带前面的 ${got.limit} 字，后面的她看不到，可以在这里删减。`
                : `已写 ${n} 字；每轮都会带上（最多 ${got.limit} 字）。`;
            };
            $('personaText').oninput = count; count();
            $('openPersonaSources').onclick = () => openPersonaSources(b.dataset.persona, got.name, got.fiction);
            if ($('openPersonaBiography')) $('openPersonaBiography').onclick = () => openPersonaBiography(b.dataset.persona, got.name, got.biography);
            $('personaSave').onclick = async () => {
              const style = $('personaPhotoStyle').value, source_work = $('personaPhotoWork').value.trim();
              if (!style && source_work) return toast('请选择角色照片的画风。');
              const appearance = style ? {style, source_work} : null;
              try { await act('persona_save', { id: b.dataset.persona, text: $('personaText').value, ...(appearance ? {appearance} : {}) }); toast('已保存，从她下一次回答起生效。'); close(); openSettings(); }
              catch (e) { toast(e.message); }
            };
          });
      });
      $('dialog').querySelectorAll('[data-plugin-adopt]').forEach(b => b.onclick = async () => {
        try { await act('plugin_adopt', { id: b.dataset.pluginAdopt }); toast('已经移到插件里，照常在用。'); await refresh(); } catch (e) { toast(e.message); }
        openSettings();
      });
      $('dialog').querySelectorAll('[data-plugin-del]').forEach(b => b.onclick = async () => {
        if (await confirmBox('删除插件', `删除插件「${b.dataset.name}」吗？`)) { try { await act('plugin_delete', { id: b.dataset.pluginDel }); await refresh(); } catch (e) { toast(e.message); } }
        openSettings();
      });
      // the older copy she was shown goes with its own action and mark: a list changed meanwhile is refused, never
      // turned into deleting another plugin under that id (Codex review 2026-12-06)
      $('dialog').querySelectorAll('[data-plugin-clear]').forEach(b => b.onclick = async () => {
        if (await confirmBox('清掉旧副本', `删掉你以前装的「${b.dataset.name}」旧副本吗？软件自带的这份照常能用。`)) { try { await act('plugin_clear_copy', { id: b.dataset.pluginClear, copy: b.dataset.copy }); await refresh(); } catch (e) { toast(e.message); } }
        openSettings();
      });
      if ($('defaultDrawer')) $('defaultDrawer').onchange = async e => { try { await act('default_drawer', { drawer: e.target.value }); toast('以后没点名时就由它来画。'); } catch (err) { toast(err.message); } };
      clampLong();
      // The add area (plan step 4): the drop box with its file and folder pickers, a pasted address, and the cards
      // of what came in; 装上 on a card is the only way in.
      $('dialog').querySelectorAll('[data-pick]').forEach(i => i.onchange = () => installFiles([...i.files].map(f => [f, f.name]), space));
      $('dialog').querySelectorAll('[data-pick-folder]').forEach(b => b.onclick = () => b.nextElementSibling.click());
      $('dialog').querySelectorAll('[data-pick-dir]').forEach(i => i.onchange = () => installFiles([...i.files].map(f => [f, f.webkitRelativePath || f.name]), space));
      $('dialog').querySelectorAll('[data-fetch]').forEach(b => b.onclick = async () => {
        const url = $('dialog').querySelector('[data-fetch-url]').value.trim();
        if (!url) return;
        b.disabled = true; toast('正在下载，看看是什么，大的仓库要等一会儿…');
        let r; try { r = await act('plugin_fetch', { url }); } catch (e) { b.disabled = false; return toast(e.message); }
        if (space !== S.space.id) return;
        inboxCards = r.cards;
        if (r.web) return addWebService(r.web, space);  // a service's web page, not a package
        if (r.say) toast(r.say);
        openSettings();
      });
      $('dialog').querySelectorAll('[data-web-add]').forEach(b => b.onclick = () => addWebService(null, space));
      $('dialog').querySelectorAll('[data-fetch-url]').forEach(i => i.onkeydown = e => { if (e.key === 'Enter') $('dialog').querySelector('[data-fetch]').click(); });
      $('dialog').querySelectorAll('[data-card-install]').forEach(b => b.onclick = async () => {
        b.disabled = true;
        const enable = b.closest('.add-card').querySelector('[data-install-enable]').checked;
        let r = null; try { r = await act('plugin_install', { id: b.dataset.cardInstall, enable }); } catch (e) { toast(e.message); }
        if (space !== S.space.id) return;
        if (r) { inboxCards = r.cards; if (r.say) toast(r.say); }
        openSettings(false, r);
      });
      // The install helper: what is in the package goes into the input box as an attachment with a question; the
      // user picks who to ask and sends it, so nothing is spent until then.
      $('dialog').querySelectorAll('[data-inbox-ask]').forEach(b => b.onclick = async () => {
        if (b.disabled) return;
        b.disabled = true;  // a second click would attach it twice
        let r; try { r = await act('plugin_ask', { id: b.dataset.inboxAsk }); } catch (e) { b.disabled = false; return toast(e.message); }
        if (space !== S.space.id) { b.disabled = false; return toast('空间状态已变化，请确认当前空间后重试。'); }
        $('modal').hidden = true; await panelTeardown('closed'); $('dialog').innerHTML = ''; settingsTop = null;
        await upload(new File([r.text], r.file, { type: 'text/markdown' }), space);
        if (space !== S.space.id) return;
        const now = $('input').value.trim();
        $('input').value = now ? now + '\n' + r.ask : r.ask; grow(); editDraft();
        $('input').focus();
        toast('已放进输入框：@ 你想问的成员再发出去。');
      });
      $('dialog').querySelectorAll('[data-inbox-drop]').forEach(b => b.onclick = async () => {
        let r = null; try { r = await act('plugin_inbox_drop', { id: b.dataset.inboxDrop }); inboxCards = r.cards; } catch (e) { toast(e.message); }
        openSettings(false, r);
      });
      $('dialog').querySelectorAll('[data-skill-del]').forEach(b => b.onclick = async () => {
        if (await confirmBox('删除技能', `删除技能「${b.dataset.name}」吗？删了大家都用不了，需要的话成员可以再写。`)) {
          try { await act('skill_delete', { id: b.dataset.skillDel }); } catch (e) { toast(e.message); }
        }
        openSettings();
      });
      if ($('savePins')) $('savePins').onclick = async () => {
        try {
          for (const i of $('dialog').querySelectorAll('[data-pin]')) {
            const v = info.versions.find(x => x.member === i.dataset.pin);
            if (v && v.pinned !== i.value.trim()) await act('pin_model', { member: i.dataset.pin, model: i.value.trim() });
          }
          toast('已保存，从她们下一次回答起生效。');
        } catch (e) { toast(e.message); }
        openSettings();
      };
      $('dialog').querySelectorAll('[data-compare]').forEach(b => b.onclick = async () => {
        const who = label(b.dataset.compare);
        const text = await ask(`${who}：新旧版本对比`, '写一句你想让两个版本都回答的话。会带上她平时的记忆和最近的聊天，但这次的回答不会记下来。');
        if (!text) return openSettings();
        const older = await ask(`${who}：新旧版本对比`, '第一个版本（一般是现在用的）。', b.dataset.current || '');
        if (!older) return openSettings();
        const newer = await ask(`${who}：新旧版本对比`, '第二个版本（想换成的那个，按那家写的模型名填）。');
        if (!newer) return openSettings();
        try { await act('compare_models', { member: b.dataset.compare, text, models: [older, newer] }); toast('两个版本正在回答，好了会弹出来。'); } catch (e) { toast(e.message); }
      });
      if ($('ctUse')) $('ctUse').onclick = async () => {
        if (!await confirmBox('换管家模型', '从现在起管家改用这个模型分章节。已有的记忆不受影响。确定吗？')) return openSettings();
        try { await act('caretaker_use', { path: $('ctModel').value, gpu: $('ctGpu').checked }); } catch (e) { toast(e.message); } openSettings();
      };
      if ($('versionBack')) $('versionBack').onclick = async () => { const r = await act('version_rollback'); toast(`下次打开软件时会换回 ${r.version}。`); };
    });
}

// ----- the statistics page (user request 2026-10-28): numbers and charts only, never the chat ----------------
// in English the 万 is not a unit people read: 4M, 12.5K (user 2026-11-29)
const bigNumber = n => {
  if (window.I18N?.lang !== 'en') return n >= 10000 ? (n / 10000).toFixed(n >= 100000 ? 0 : 1) + ' 万' : String(n);
  const [size, mark] = n >= 1e9 ? [1e9, 'B'] : n >= 1e6 ? [1e6, 'M'] : n >= 1e3 ? [1e3, 'K'] : [1, ''];
  return size === 1 ? String(n) : Number((n / size).toFixed(n / size >= 100 ? 0 : 1)) + mark;
};
function lineChart(days, key, color, unit) {
  const W = 320, H = 150, L = 8, R = 8, T = 22, B = 24;
  const pts = days.map((d, i) => ({ i, y: d[key] })).filter(p => p.y !== null && p.y !== undefined);
  if (!pts.length) return '<div class="muted chart-empty">还没有数据</div>';
  const max = Math.max(...pts.map(p => p.y)) * 1.15 || 1, n = Math.max(1, days.length - 1);
  const x = i => days.length === 1 ? W / 2 : L + (W - L - R) * i / n, y = v => T + (H - T - B) * (1 - v / max);
  const line = pts.map(p => `${x(p.i).toFixed(1)},${y(p.y).toFixed(1)}`).join(' '), last = pts[pts.length - 1];
  return `<svg viewBox="0 0 ${W} ${H}" class="chart" role="img">`
    + `<line x1="${L}" y1="${H - B}" x2="${W - R}" y2="${H - B}" style="stroke: rgba(var(--fg-rgb), .16)"/>`
    + (pts.length > 1 ? `<polyline points="${line}" fill="none" stroke="${color}" stroke-width="2.2" stroke-linejoin="round"/>` : '')
    + pts.map(p => `<circle cx="${x(p.i).toFixed(1)}" cy="${y(p.y).toFixed(1)}" r="${pts.length > 20 ? 1.5 : 3}" fill="${color}"/>`).join('')
    + `<text x="${Math.min(x(last.i), W - R)}" y="${Math.max(12, y(last.y) - 8)}" text-anchor="end" class="chart-v">${bigNumber(last.y)}${unit}</text>`
    + `<text x="${L}" y="${H - 6}" class="chart-x">${days[0].label}</text>`
    + (days.length > 1 ? `<text x="${W - R}" y="${H - 6}" text-anchor="end" class="chart-x">${days[days.length - 1].label}</text>` : '')
    + '</svg>';
}
// The usage ledger, drawn (roadmap 74; user 2026-11-05: "做成一个可视化ui", no receipts): token parts are the same three
// for everyone; money stays 未提供 until a price is known, and the two billings are never added together.
const USAGE_PARTS = [['hit', '命中缓存', '#c9c3f0'], ['miss', '未命中缓存', '#7f77dd'], ['output', '输出', '#d07a2a']];
const MEMBER_COLORS = ['#7f77dd', '#1d9e75', '#d07a2a', '#5f8fbf', '#c4553a', '#8a8478'];
const tokens = t => t.hit + t.miss + t.output;
function money(m) {
  const parts = Object.entries(m || {}).map(([c, v]) => `${c === 'USD' ? '$' : c === 'CNY' ? '¥' : c + ' '}${v < 1 ? v.toFixed(4) : v.toFixed(2)}`);
  return parts.length ? parts.join(' + ') : '';
}
function moneyCard(side) {  // one billing's own sub-tally: its money and its own unpriced calls
  const known = money(side.money);
  if (!side.calls) return '—';
  return known ? known + (side.unpriced ? `<div class="muted">另有 ${side.unpriced} 次未提供</div>` : '') : '未提供';
}
const BILLING_COLUMNS = [
  ['api', '真实 API', '按次付费，金额是按单价算出的计算值（人民币），不是账单'],
  ['subscription', '订阅', '号主包月承担；金额是按 API 单价折算的估值，不是实际扣费'],
];
function billingColumn(side, title, note) {  // today's money and tokens for one billing, and who it covers
  const who = side.labels && side.labels.length ? side.labels.map(esc).join('、') : '今天没有';
  return `<div class="stat-card usage-billing"><div class="muted">今天 · ${title}</div><div class="stat-num">${moneyCard(side)}</div>
    <div class="muted">${bigNumber(tokens(side))} token · ${side.calls} 次${side.work ? `（【WORK】${side.work} 次）` : ''}</div>
    <div class="muted">命中缓存 ${bigNumber(side.hit)} · 未命中 ${bigNumber(side.miss)} · 输出 ${bigNumber(side.output)}${side.unknown ? ` · ${side.unknown} 次没给用量` : ''}</div>
    <div class="muted">覆盖：${who}</div><div class="muted usage-note">${note}</div></div>`;
}
function usageStack(parts, max, height) {  // one horizontal bar: cache hit, cache miss, output
  return `<div class="usage-stack" style="height:${height}px">` + USAGE_PARTS.map(([k, l, c]) => parts[k]
    ? `<i style="width:${(parts[k] / max * 100).toFixed(2)}%;background:${c}" title="${l} ${parts[k]}"></i>` : '').join('') + '</div>';
}
function usageColumns(buckets, labels, who) {  // tokens per bucket, one colour per member
  const W = 660, H = 170, L = 8, R = 8, T = 18, B = 24, n = buckets.length;
  const sums = buckets.map(b => Object.values(b).reduce((a, p) => a + p[0] + p[1] + p[2], 0)), max = Math.max(...sums);
  if (!max) return '<div class="muted chart-empty">这段时间没有记录</div>';
  const step = (W - L - R) / n, w = Math.max(2, Math.min(28, step * 0.7)), y = v => (H - T - B) * v / max;
  let bars = '';
  buckets.forEach((b, i) => {
    let top = H - B;
    who.forEach((m, j) => {
      const p = b[m]; if (!p) return;
      const h = y(p[0] + p[1] + p[2]); top -= h;
      bars += `<rect x="${(L + step * i + (step - w) / 2).toFixed(1)}" y="${top.toFixed(1)}" width="${w.toFixed(1)}" height="${h.toFixed(1)}" fill="${MEMBER_COLORS[j % MEMBER_COLORS.length]}"><title>${esc(labels[i])} ${esc(label(m))} ${bigNumber(p[0] + p[1] + p[2])}</title></rect>`;
    });
  });
  const peak = sums.indexOf(max);
  return `<svg viewBox="0 0 ${W} ${H}" class="chart" role="img">`
    + `<line x1="${L}" y1="${H - B}" x2="${W - R}" y2="${H - B}" style="stroke: rgba(var(--fg-rgb), .16)"/>` + bars
    + `<text x="${Math.min(W - R, Math.max(L + 30, L + step * (peak + 0.5)))}" y="${Math.max(12, H - B - y(max) - 5)}" text-anchor="middle" class="chart-v">${bigNumber(max)}</text>`
    + `<text x="${L}" y="${H - 6}" class="chart-x">${esc(labels[0])}</text>`
    + (n > 1 ? `<text x="${W - R}" y="${H - 6}" text-anchor="end" class="chart-x">${esc(labels[n - 1])}</text>` : '')
    + '</svg>';
}
function usageSection(u, buckets, spanName, all) {
  if (!u || !u.since) return '<h3>用量</h3><p class="muted">还没有用量记录：从这个功能装上以后，每次叫成员都会记一笔。</p>';
  const card = (title, value, sub) => `<div class="stat-card"><div class="muted">${title}</div><div class="stat-num">${value}</div>${sub ? `<div class="muted">${sub}</div>` : ''}</div>`;
  const d = u.today, who = u.members.map(m => m.member), most = Math.max(1, ...u.members.map(tokens));
  const legend = '<div class="usage-legend">' + USAGE_PARTS.map(([, l, c]) => `<span><i style="background:${c}"></i>${l}</span>`).join('') + '</div>';
  const memberLegend = '<div class="usage-legend">' + who.map((m, j) => `<span data-i18n-skip><i style="background:${MEMBER_COLORS[j % MEMBER_COLORS.length]}"></i>${esc(label(m))}</span>`).join('') + '</div>';
  const mostRecent = Math.max(1, ...u.recent.map(r => (r.hit || 0) + (r.miss || 0) + (r.output || 0)));
  return `<h3>用量（从 ${esc(u.since)} 开始记）</h3>
    <div class="stat-cards usage-two">
      ${card('今天叫了', d.calls + ' 次', [d.retries ? `重试 ${d.retries} 次` : '', d.work ? `【WORK】${d.work} 次` : ''].filter(Boolean).join(' · '))}
      ${card('今天用的 token', bigNumber(tokens(d)), `命中缓存 ${bigNumber(d.hit)} · 未命中 ${bigNumber(d.miss)} · 输出 ${bigNumber(d.output)}`)}
    </div>
    <div class="stat-cards usage-two">${BILLING_COLUMNS.map(([b, title, note]) => billingColumn(d[b], title, note)).join('')}</div>
    <p class="muted">真实花费和订阅折算分开算，从不相加。命中缓存是重复送进去的旧内容，比未命中便宜很多（大约十分之一）；改项目时来回很多次，这一段会很长。【WORK】是改项目的轮次。金额要等填好单价才算得出，没有单价的显示“未提供”。</p>
    <h3>各成员（${all ? '全部' : '这 ' + esc(spanName)}）</h3>${legend}
    ${u.members.map(m => `<div class="stat-member">${avatar(m.member, 26)}<span class="stat-name" data-i18n-skip>${esc(m.label)}</span>
      <div class="stat-bars">${usageStack(m, most, 14)}<div class="muted usage-line">${bigNumber(tokens(m))} token · ${m.calls} 次${m.retries ? `（重试 ${m.retries}）` : ''}`
        + `${m.work ? ` · 【WORK】${m.work} 次` : ''}${m.unknown ? ` · ${m.unknown} 次没给用量` : ''}</div></div>
      <span class="stat-tags"><b>${m.billing === 'api' ? '真实 API' : '订阅折算'}</b><b>${moneyCard(m[m.billing] || m.api).replace(/<div[^>]*>.*<\/div>/, '')}</b>${m.member === 'deepseek' ? `<small>花费仅含有价格及完整用量记录的调用；未计价 ${m.api.unpriced} 次</small>` : ''}</span></div>`).join('')
      || `<p class="muted">这段时间没有成员被叫。</p>`}
    <h3>用量随时间</h3>${memberLegend}
    <div class="chart-box">${usageColumns(u.buckets, buckets.map(b => b.label), who)}</div>
    <h3>最近 ${u.recent.length} 次</h3>${legend}
    <div class="usage-recent">${u.recent.map(r => `<div class="usage-row"><span class="muted">${esc(r.at)}</span>${avatar(r.member, 20)}<span class="usage-who">${asWritten(r.label)}${r.work ? '<b class="usage-work">【WORK】</b>' : ''}${r.retry ? '<b>重试</b>' : ''}</span>`
      + (r.hit === null && r.miss === null && r.output === null ? '<span class="muted">没给用量</span>'
        : usageStack({ hit: r.hit || 0, miss: r.miss || 0, output: r.output || 0 }, mostRecent, 10)
          + `<span class="usage-num">${bigNumber((r.hit || 0) + (r.miss || 0) + (r.output || 0))}</span>`) + '</div>').join('')}</div>`;
}
const SPANS = [['6h', '6 小时'], ['12h', '12 小时'], ['24h', '24 小时'], ['7d', '7 天'], ['30d', '30 天'], ['all', '全部']];
function quotaDuration(minutes) {
  return minutes == null ? '时段未提供' : minutes % 1440 === 0 ? `${minutes / 1440} 天`
    : minutes % 60 === 0 ? `${minutes / 60} 小时` : `${minutes} 分钟`;
}
function quotaReset(value, compact = false) {
  if (!value) return '重置时间未提供';
  const expired = value <= Date.now() / 1000;
  if (compact && expired) return '等待额度更新';
  const options = compact ? { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false } : { hour12: false };
  return new Date(value * 1000).toLocaleString('zh-CN', options) + ' 重置' + (expired ? '（已过重置时间，等待新数据）' : '');
}
function renderMemberQuotas() {
  document.querySelectorAll('[data-quota]').forEach(button => {
    const member = S.members.find(m => m.id === button.dataset.quota);
    const billing = member.api || member.by_key ? 'api' : 'subscription';
    const row = quotaRows.find(m => m.member === member.id && m.billing === billing);
    const prefix = billing === 'api' ? 'API · ' : '订阅 · ';
    let text = '', resetText = '', warning = quotaFailed;
    if (quotaFailed) text = '额度更新失败';
    else if (row) {
      const balance = row.balance || (row.balances || [])[0];
      const windows = (row.windows || []).filter(w => w.used_percent != null);
      const window = windows.find(w => w.bucket === row.main) || windows[0];
      if (row.failed) text = billing === 'api' ? '余额更新失败' : '额度查询失败';
      else if (row.refreshing && !row.updated) text = '正在查询额度…';
      else if (balance) text = (balance.currency === 'CNY' ? '¥' : '$') + balance.total;
      else if (window) text = window.resets_at && window.resets_at <= Date.now() / 1000 ? '等待额度更新'
        : `${quotaDuration(window.minutes).replaceAll(' ', '')}剩${Math.round((100 - window.used_percent) * 100) / 100}%`;
      else if (row.updated && row.message !== '未提供额度状态') text = row.message || '';
      if (text && billing === 'subscription' && row.updated && !row.failed) {
        const resetWindow = window || (row.windows || []).find(w => w.bucket === row.main) || (row.windows || [])[0];
        resetText = quotaReset(resetWindow ? resetWindow.resets_at : row.resets_at, true);
      }
      warning = row.failed || row.available === false || (window && window.used_percent >= 90)
        || ['接近额度上限', '已达到额度上限'].includes(row.message);
    }
    // Subscription ratios use a ring; API money stays visible and is never turned into a percentage.
    const windows = (row?.windows || []).filter(w => w.used_percent != null);
    const main = windows.find(w => w.bucket === row?.main) || windows[0];
    const stale = main?.resets_at && main.resets_at <= Date.now() / 1000;
    const remaining = main && !stale && !quotaFailed && !row.failed && Number.isFinite(main.used_percent)
      ? Math.max(0, Math.min(100, 100 - main.used_percent)) : null;
    let hint = '额度未更新';
    if (remaining !== null) {
      hint = `剩 ${Math.round(remaining)}%`;
      if (main.resets_at) {
        const reset = new Date(main.resets_at * 1000), now = new Date();
        const options = {hour: '2-digit', minute: '2-digit', hour12: false};
        if (reset.toDateString() !== now.toDateString()) Object.assign(options, {month: 'numeric', day: 'numeric'});
        hint += ` · ${reset.toLocaleString('zh-CN', options)} 重置`;
      }
    }
    button.classList.toggle('quota-api', billing === 'api');
    button.innerHTML = billing === 'api' ? `<span class="quota-balance">${esc(text)}</span>`
      : `<svg class="quota-ring" viewBox="0 0 20 20" aria-hidden="true"><circle class="quota-track" cx="10" cy="10" r="8"/><circle class="quota-value" cx="10" cy="10" r="8" pathLength="100"/></svg><span class="quota-detail">${esc(hint)}</span>`;
    button.classList.toggle('quota-unknown', remaining === null);
    const ring = button.querySelector('.quota-value');
    if (ring) ring.style.strokeDashoffset = String(remaining === null ? 100 : 100 - remaining);
    button.hidden = billing === 'api' && !text;
    button.classList.toggle('quota-low', billing === 'subscription' && remaining !== null && remaining <= 30);
    button.classList.toggle('quota-warning', !!warning || billing === 'subscription' && remaining !== null && remaining <= 10);
    const windowsTip = (row?.windows || []).map(w => `${quotaDuration(w.minutes)}：${w.used_percent == null ? '比例未提供' : `已用 ${w.used_percent}%`}；${quotaReset(w.resets_at)}`).join('\n')
      || (row?.updated && billing === 'subscription' ? quotaReset(row.resets_at) : '');
    button.title = billing === 'subscription' ? hint : prefix + (row ? row.note + (windowsTip ? '\n' + windowsTip : '') + (row.updated ? '\n数据时间：' + new Date(row.updated * 1000).toLocaleString('zh-CN') : '') : '尚未取得额度数据。') + (text ? '\n' + text : '') + (resetText ? '\n' + resetText : '') + '\n点击查看详情';
    button.setAttribute('aria-label', billing === 'subscription' ? hint + '，点击查看统计' : text + '，点击查看统计');
  });
}
function quotaCards(rows) {
  const when = value => value ? new Date(value * 1000).toLocaleString('zh-CN', { hour12: false }) : '未提供';
  return rows.map(m => {
    const balances = (m.balances || []).map(b => `<div class="stat-num">${esc(b.currency === 'CNY' ? '人民币 ¥' : '美元 $')}${esc(b.total)}</div>`).join('');
    const windows = (m.windows || []).map(w => {
      const duration = quotaDuration(w.minutes);
      const expired = w.resets_at && w.resets_at <= Date.now() / 1000;
      const amount = w.used_percent === null ? '已用比例未提供' : expired ? `上次已用 ${esc(w.used_percent)}% · 当前剩余未提供`
        : `已用 ${esc(w.used_percent)}% · 剩余 ${esc(Math.round((100 - w.used_percent) * 100) / 100)}%`;
      return `<div><b>${esc(duration)}</b>${w.bucket !== m.main ? ` · ${asWritten(w.bucket)}` : ''}<span>：</span><span>${amount}</span>`
        + `<div class="muted">${esc(quotaReset(w.resets_at))}</div></div>`;
    }).join('');
    return `<div class="stat-card">${avatar(m.member, 24)} <b data-i18n-skip>${esc(m.label)}</b> · <span>${m.billing === 'api' ? 'API 密钥' : m.billing === 'subscription' ? '订阅登录' : '其他连接'}</span>${balances}${windows}`
      + `${!balances && !windows ? `<div class="stat-num">${m.refreshing && !m.updated ? '正在查询额度…' : '未提供'}</div>` : ''}`
      + `${m.available === false ? '<div class="bad">账户余额不足以继续调用</div>' : ''}`
      + `${m.verifying ? '<div class="muted">刚查到余额已用完，正在再查一次确认；上面显示的是上一次的读数</div>' : ''}`
      + `${m.message ? `<div class="${m.failed ? 'bad' : 'muted'}">${esc(m.message)}</div>` : ''}`
      + `${!windows && m.updated && m.billing === 'subscription' ? `<div class="muted">${esc(quotaReset(m.resets_at))}</div>` : ''}`
      + `<div class="muted">${m.updated ? `${m.failed ? '上次成功' : '数据'}时间：${esc(when(m.updated))}` : '尚未取得额度数据'}</div>`
      + `<div class="muted">${esc(m.note)}</div></div>`;
  }).join('');
}
function monitorQuota() {
  // One monitor feeds the sidebar and the statistics dialog. Never call a model to refresh.
  async function refresh() {
    try {
      if (!document.hidden) {
        const data = await act('quota');
        quotaRows = data.members; quotaFailed = false;
      }
    } catch (e) {
      quotaFailed = true;
    } finally {
      renderMemberQuotas();
      const target = $('quotaCards');
      if (target) target.innerHTML = quotaFailed ? '<p class="muted">额度暂时取不到，稍后自动重试。</p>' : quotaCards(quotaRows);
      setTimeout(refresh, 15000);
    }
  }
  refresh();
}
let statsSpan = 'all';
async function openMonthlyReview() {
  const space = S.space.id, turn = spaceTurn, request = actionsIn(space);
  const member = S.space.members[0], label = S.space.name;
  let revision = 0, other = '';
  await dialog('<div id="monthlyReview" aria-busy="true"><h2>每月变化</h2><p role="status">正在读取…</p></div><div class="actions"><button class="ghost" data-close>关闭</button></div>', close => {
    const panel = $('monthlyReview');
    const showing = () => panel.isConnected && !$('modal').hidden && turn === spaceTurn && S.space.id === space;
    const fragments = diff => diff === null ? '<p class="muted">缺少版本，无法标出改动。</p>' :
      diff.map(part => '<div class="monthly-difference">'
        + (part.before ? '<div>之前　<del data-i18n-skip>' + esc(part.before) + '</del></div>' : '')
        + (part.after ? '<div>之后　<ins data-i18n-skip>' + esc(part.after) + '</ins></div>' : '') + '</div>').join('');
    const status = {verified: '已核实', pending: '待核对', insufficient: '依据不足'};
    const entry = row => '<details class="review-item"><summary>' + asWritten(new Date(row.saved_at).toLocaleString()) + ' · <span>'
      + (row.personal ? '自己的生活' : '和你相处') + '</span> · <span>' + status[row.status] + '</span></summary>'
      + (row.reason ? '<p data-i18n-skip>' + esc(row.reason) + '</p>' : '')
      + fragments(row.difference)
      + (row.event ? '<p>经历 · ' + asWritten(row.event.title) + '　' + esc(row.event.when.replace('T', ' '))
        + (row.event.result ? '　' + asWritten(row.event.result) : '') + '</p>' : '')
      + (row.correction ? '<p>更正 · ' + asWritten(row.correction) + '</p>' : '')
      + (row.original ? '<button type="button" class="ghost" data-monthly-original="' + row.original + '">查看聊天原话</button>' : '')
      + '</details>';
    const growthStatus = {active: '正在使用', superseded: '已有更新', pending: '依据已更正', revoked: '已撤回'};
    const growthEntry = row => '<details class="review-item"><summary>' + asWritten(row.topic) + ' · '
      + growthStatus[row.status] + '</summary><p>' + asWritten(row.text) + '</p>'
      + (row.reason ? '<p>' + asWritten(row.reason) + '</p>' : '')
      + (row.evidence.length ? '<ul>' + row.evidence.map(item => '<li>' + esc(item.day) + '　'
        + asWritten(item.title) + (item.detail ? '　' + asWritten(item.detail) : '') + '</li>').join('') + '</ul>' : '')
      + (row.status !== 'revoked' ? '<button type="button" class="ghost" data-growth-revoke="' + esc(row.id)
        + '">撤回这条变化</button>' : '') + '</details>';
    const browsedEntry = row => '<li>' + esc(row.when.slice(5, 16).replace('T', ' ')) + '　' + asWritten(row.place) + '　'
      + (row.link ? '<a href="' + esc(row.link) + '" target="_blank" rel="noopener noreferrer">' + asWritten(row.title) + '</a>'
        : asWritten(row.title))
      + (row.feeling ? '<div class="muted">' + asWritten(row.feeling) + '</div>' : '') + '</li>';
    const average = stats => stats.average === null ? '样本不足' : stats.average.toLocaleString();
    const change = stats => stats.difference !== null ? (stats.difference > 0 ? '+' : '') + stats.difference.toLocaleString()
      : stats.average === null ? '本月样本不足' : stats.previous_samples ? '上月样本不足' : '缺少上月资料';
    async function load(value) {
      const current = ++revision;
      panel.setAttribute('aria-busy', 'true');
      try {
        const report = await request('monthly_review', {month: value});
        if (!showing() || current !== revision) return;
        const {reference} = report;
        panel.innerHTML = '<h2>每月变化</h2><div class="row"><label>月份 <input type="month" id="monthlyDate" value="'
          + esc(report.month) + '" max="' + esc(report.last) + '"></label></div>'
          + (report.undated ? '<p class="muted">有 ' + report.undated + ' 条旧记录缺少可靠的保存时间，无法归到某个月。</p>' : '')
          + (!report.has_data ? '<p class="muted">这个月还没有可回顾的资料。</p>'
            : report.has_verified_growth || report.entries.some(row => row.status === 'verified') ? '' : '<p class="muted">这个月没有已核实的变化。</p>')
          + (report.growth?.length ? '<h3>性格变化</h3>' + report.growth.map(growthEntry).join('') : '')
          + (report.browsed?.length ? '<h3>她自己刷到的</h3><ul>' + report.browsed.map(browsedEntry).join('') + '</ul>' : '')
          + (report.entries.length ? '<h3>整页历史（只读）</h3>' + report.entries.map(entry).join('') : '')
          + (reference.source ? '<h3>原主档案 · 当前参考</h3>'
            + (reference.checked ? '<p class="muted">最近检查 · ' + esc(reference.checked) + '</p>' : '')
            + (reference.traits.length ? '<ul>' + reference.traits.map(trait => '<li data-i18n-skip>' + esc(trait) + '</li>').join('') + '</ul>' : '')
            + '<button type="button" class="ghost" id="monthlyProfile">查看「还像原主吗」</button>' : '')
          + (report.choices.length ? '<h3>角色对比</h3><label>另一位陪伴成员 <select id="monthlyOther"><option value="">请选择</option>'
            + report.choices.map(choice => '<option data-i18n-skip value="' + esc(choice.id) + '">' + esc(choice.name) + '</option>').join('')
            + '</select></label><div id="monthlyComparison" role="status"></div>' : '');
        $('monthlyDate').onchange = e => { if (e.target.value) load(e.target.value); };
        if ($('monthlyProfile')) $('monthlyProfile').onclick = () => openChatImport(member, label, reference.source);
        for (const b of panel.querySelectorAll('[data-monthly-original]')) {
          b.onclick = () => {
            close();
            $('drawer').hidden = false;
            openFound(Number(b.dataset.monthlyOriginal), '').catch(e => toast(e.message));
          };
        }
        for (const button of panel.querySelectorAll('[data-growth-revoke]')) {
          button.onclick = async () => {
            try {
              await request('monthly_growth_revoke', {id: button.dataset.growthRevoke});
              if (showing() && current === revision) await load(report.month);
            } catch (error) {
              if (showing()) toast(error.message);
            }
          };
        }
        const chooser = $('monthlyOther');
        if (!chooser) return;
        let comparing = 0;
        chooser.value = other;
        chooser.onchange = async () => {
          const selection = ++comparing, output = $('monthlyComparison');
          const choice = report.choices.find(choice => choice.id === chooser.value);
          other = choice?.id || '';
          output.textContent = choice ? '正在对比…' : '';
          if (!choice) return;
          const active = () => showing() && current === revision && selection === comparing;
          try {
            const {left, right} = await request('monthly_compare', {month: report.month, other: choice.id});
            if (!active()) return;
            const row = (name, fn) => '<tr><th scope="row">' + name + '</th><td>' + fn(left) + '</td><td>' + fn(right) + '</td></tr>';
            output.innerHTML = '<table><thead><tr><th scope="col">同月对比</th><th scope="col">'
              + asWritten(label) + '</th><th scope="col">' + asWritten(choice.name) + '</th></tr></thead><tbody>'
              + row('陪伴成员的发言样本', stats => stats.samples)
              + row('平均单条字数', average)
              + row('平均字数较上月', change)
              + row('已核实的变化', stats => stats.verified) + '</tbody></table>';
          } catch (e) { if (active()) output.textContent = e.message; }
        };
        chooser.onchange();
      } catch (e) {
        if (showing() && current === revision) {
          if ($('monthlyDate')) toast(e.message);
          else panel.textContent = e.message;
        }
      } finally {
        if (showing() && current === revision) panel.setAttribute('aria-busy', 'false');
      }
    }
    load('');
  });
}

async function openStats(span, space = S.space.id) {
  statsSpan = span || statsSpan;
  let s;
  try { s = await act('dashboard', { span: statsSpan, space }); } catch (e) { return toast(e.message); }
  if (space !== S.space.id) return;
  const t = s.totals, most = Math.max(1, ...s.members.map(m => m.rounds)), slowest = Math.max(1, ...s.members.map(m => m.seconds));
  const pc = v => Math.round((v || 0) * 100) + '%';
  const card = (label, value, sub) => `<div class="stat-card"><div class="muted">${label}</div><div class="stat-num">${value}</div>${sub ? `<div class="muted">${sub}</div>` : ''}</div>`;
  const hourly = ['6h', '12h', '24h'].includes(s.span), per = hourly ? (s.span === '6h' ? '每半小时' : '每小时') : '每天';
  const name = SPANS.find(x => x[0] === s.span)[1];
  const usage = usageSection(s.usage, s.buckets, name, s.span === 'all');
  dialog(`<h2>统计 · ${esc(s.space)}</h2>
    <p class="muted">只有数字和图表，不显示聊天内容，可以放心截图、录屏。看的是你现在所在的这个空间。</p>
    <h3>账户剩余额度</h3><p class="muted">这是账户共用额度，不受下方统计时间范围影响。成员栏每 15 秒刷新显示；以标出的数据时间为准。</p>
    <div id="quotaCards" class="stat-cards usage-two">${quotaFailed ? '<p class="muted">额度暂时取不到，稍后自动重试。</p>' : quotaRows.length ? quotaCards(quotaRows) : '<p class="muted">正在读取额度…</p>'}</div>
    <div class="span-pick">${SPANS.map(([k, v]) => `<button class="${k === s.span ? 'on' : ''}" data-span="${k}">${v}</button>`).join('')}</div>
    <div class="stat-cards">
      ${card('一起用了', t.together + ' 天')}
      ${card('聊天总字数', bigNumber(t.chars), s.span === 'all' ? t.messages + ' 条消息' : `这 ${name}：+${bigNumber(t.span_chars)} 字，${t.span_messages} 条`)}
      ${card('聊过的阶段', t.remembered + ' 章')}
    </div>
    ${ProgressUI.statistics(s.durations)}
    <h3>聊得越来越多，每次发给 AI 的量却不跟着涨</h3>
    <div class="chart-row">
      <div class="chart-box"><div class="muted">聊天总字数（累计）</div>${lineChart(s.buckets, 'total_chars', '#7f77dd', '')}</div>
      <div class="chart-box"><div class="muted">每次发给 AI 的字数（${per}平均）</div>${lineChart(s.buckets, 'prompt', '#1d9e75', '')}</div>
    </div>
    <div class="chart-row">
      <div class="chart-box"><div class="muted">聊天回复用时（${per}平均，秒）</div>${lineChart(s.buckets, 'seconds', '#d07a2a', ' 秒')}</div>
      <div class="chart-box"><div class="muted">改项目用时（${per}平均，分钟）</div>${lineChart(s.buckets, 'build', '#c4553a', ' 分')}</div>
    </div>
    <div class="chart-row">
      <div class="chart-box"><div class="muted">${per}聊了多少字</div>${lineChart(s.buckets, 'chars', '#8a8478', '')}</div>
      <div class="chart-box"><div class="muted">${per}改了几次项目</div>${lineChart(s.buckets, 'builds', '#5f8fbf', ' 次')}</div>
    </div>
    <h3>各成员</h3>
    ${s.members.map(m => `<div class="stat-member">${avatar(m.member, 26)}<span class="stat-name" data-i18n-skip>${esc(m.label)}</span>
      <div class="stat-bars"><div class="bar"><i style="width:${(m.rounds / most * 100).toFixed(0)}%;background:#7f77dd"></i><span>${m.rounds} 轮（聊天 ${m.chat}`
        + `${m.builds ? `、改项目 ${m.builds}` : ''}${m.draws ? `、画图 ${m.draws}` : ''}）</span></div>
        <div class="bar"><i style="width:${(m.seconds / slowest * 100).toFixed(0)}%;background:#d07a2a"></i><span>聊天平均 ${m.seconds} 秒</span></div></div>
      <span class="stat-tags">${m.builds ? `<b>改项目平均 ${m.build_minutes} 分</b>` : ''}${m.draws ? `<b>画图平均 ${m.draw_seconds} 秒</b>` : ''}<b class="${m.fail ? 'bad' : ''}">失败 ${pc(m.fail)}</b><b>你停掉的 ${pc(m.stopped)}</b></span></div>`).join('')
      || `<p class="muted">${s.span === 'all' ? '还没有成员回答过。' : '这段时间没有成员回答。'}</p>`}
    ${usage}
    <div class="actions"><button class="primary" data-close>看完了</button></div>`, () => {
    $('dialog').classList.add('wide');
    $('dialog').querySelectorAll('[data-span]').forEach(b => b.onclick = () => openStats(b.dataset.span, space));
  });
}

// ----- @ to call a member (user request 2026-10-28: typing full names is tiring) ---------------------------
function wireMentions() {
  const input = $('input'), pick = document.createElement('div');
  pick.id = 'mentionPick'; pick.className = 'mention-pick'; pick.hidden = true;
  $('composer').appendChild(pick);
  let list = [], at = -1, chosen = 0;
  const query = () => {  // the "@xx" right before the caret, if any
    const before = input.value.slice(0, input.selectionStart), m = before.match(/@([^\s@，,。]{0,12})$/);
    return m ? { start: before.length - m[0].length, text: m[1].toLowerCase() } : null;
  };
  const close = () => { pick.hidden = true; list = []; };
  const show = () => {
    const q = query();
    if (!q || !S) return close();
    list = S.members.filter(m => m.enabled && [m.label, m.id, ...(m.nicks || [])].some(w => String(w).toLowerCase().includes(q.text)));
    if (!list.length) return close();
    at = q.start; chosen = Math.min(chosen, list.length - 1);
    pick.innerHTML = list.map((m, i) => `<div class="opt${i === chosen ? ' on' : ''}" data-i="${i}">${avatar(m.id, 20)}${asWritten(m.label)}`
      + (m.nicks && m.nicks.length ? `<span class="muted" data-i18n-skip>${esc(m.nicks.join('、'))}</span>` : '') + '</div>').join('');
    pick.querySelectorAll('.opt').forEach(o => o.onmousedown = e => { e.preventDefault(); put(+o.dataset.i); });
    pick.hidden = false;
  };
  const put = i => {
    const m = list[i], end = input.selectionStart;
    input.value = input.value.slice(0, at) + '@' + m.label + ' ' + input.value.slice(end);
    const caret = at + m.label.length + 2;
    input.setSelectionRange(caret, caret); close(); input.focus(); grow(); editDraft();
  };
  input.addEventListener('input', () => { chosen = 0; show(); });
  input.addEventListener('blur', () => setTimeout(close, 150));
  input.addEventListener('keydown', e => {  // before the Enter-to-send handler, while the list is open
    if (pick.hidden || e.isComposing) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { chosen = (chosen + (e.key === 'ArrowDown' ? 1 : list.length - 1)) % list.length; show(); }
    else if (e.key === 'Enter' || e.key === 'Tab') put(chosen);
    else if (e.key === 'Escape') close();
    else return;
    e.preventDefault(); e.stopImmediatePropagation();
  }, true);
}

// ----- home (3D yard) ----------------------------------------------------------------------------
// The members' own yard (webui/yard/, 2026-11-07: moved in from the folder they built it in). User 2026-11-10: the
// home opens in a window of its own (web.py open_home), so the chat stays usable beside it; it has time only while that
// window is open -- minimized or covered it goes on, closed it pauses. Asked again, the open one comes to the front.
async function openHome() {
  try { await act('home_window'); } catch (e) { toast('家没有打开：' + e.message); }
}

// Refresh data in place: never unload unsent text, uploads, note drafts, or settings forms.
let refreshingView = false;
async function refreshCurrentView() {
  if (refreshingView || !S || spaceMoving()) return;
  refreshingView = true;
  const space = S.space.id, tab = lane;
  try {
    if (draftSpace) {
      clearTimeout(draftTimer);
      const revision = draftRevision;
      const payload = {space: draftSpace, lane: draftLane, text: $('input').value, seq: nextDraftSeq()};
      await act('draft', payload);
      draftCache.set(draftKey(payload.space, payload.lane), payload.text);
      if (draftRevision === revision) draftDirty = false;
    }
    await refresh();
    if (S.space.id !== space || lane !== tab || spaceMoving()) return;
    await loadThread();
    await loadHomePause();
    await ProgressUI.fetchProgress();
    toast('当前界面已刷新');
  } catch (e) { toast('没有刷新，未发送的内容仍保留：' + e.message); }
  finally { refreshingView = false; }
}

function wireContextMenu() {
  const menu = document.createElement('div'); menu.id = 'contextMenu'; menu.hidden = true;
  menu.setAttribute('role', 'menu'); menu.setAttribute('aria-label', '界面操作');
  menu.innerHTML = '<button type="button" role="menuitem" data-copy-file>复制文件</button>'
    + '<button type="button" role="menuitem" data-copy-text>复制</button>'
    + '<button type="button" role="menuitem" data-copy-image>复制图片</button>'
    + '<button type="button" role="menuitem" data-paste>粘贴</button>'
    + '<button type="button" role="menuitem" data-hide-life>隐藏陪伴区</button>'
    + '<button type="button" role="menuitem" data-show-life>显示陪伴区</button>'
    + '<button type="button" role="menuitem" data-refresh>刷新当前界面</button><button type="button" role="menuitem" data-select>全选</button>';
  const fileItem = menu.querySelector('[data-copy-file]'), textItem = menu.querySelector('[data-copy-text]');
  const imageItem = menu.querySelector('[data-copy-image]'), pasteItem = menu.querySelector('[data-paste]');
  const hideLifeItem = menu.querySelector('[data-hide-life]'), showLifeItem = menu.querySelector('[data-show-life]');
  const setItem = (item, show) => { if (show) menu.prepend(item); else item.remove(); };
  document.body.append(menu);
  let target = null, fileCopy = null, edit = null, selected = '', image = null;
  const close = () => { menu.hidden = true; };
  const restoreFocus = () => { if (target?.isConnected) target.focus({preventScroll: true}); };
  const editable = el => el?.closest('textarea, input:not([type]), input:is([type=text], [type=search], [type=tel], [type=url], [type=email], [type=password]), [contenteditable="true"]');
  document.addEventListener('contextmenu', e => {
    e.preventDefault(); e.stopPropagation();
    target = e.target instanceof Element ? e.target : document.activeElement;
    edit = editable(target);
    selected = typeof edit?.value === 'string'
      ? (edit.type !== 'password' && edit.selectionStart !== null ? edit.value.slice(edit.selectionStart, edit.selectionEnd) : '')
      : getSelection()?.toString() || '';
    image = target?.closest('.pics img, .note-pic img, #viewerImg, #chips img, .interjection-files img, .md img, .file-preview-content img');
    const card = target?.closest('.file-card');
    fileCopy = card?.querySelector('.file-card-copy');
    if (fileCopy) {
      target = target.closest('button') || card.querySelector('.file-card-open');
      fileItem.disabled = fileCopy.disabled;
    }
    setItem(pasteItem, edit && !edit.matches(':disabled, [readonly]'));
    setItem(imageItem, image);
    setItem(textItem, selected && !fileCopy && !image);
    setItem(fileItem, fileCopy);
    // the companion area: hidden from its own rows, brought back from the empty side panel (user 2026-12-03)
    const blankSide = target?.closest('#sidebar') && !target.closest('button, a, summary, details, input, select, textarea, .member');
    setItem(showLifeItem, blankSide && lifeHidden() && S.spaces.some(s => s.life));
    setItem(hideLifeItem, target?.closest('#lifeTab, #spaces .space.life, #spaces .life-head') && !lifeHidden());
    menu.hidden = false;
    const r = menu.getBoundingClientRect();
    menu.style.left = Math.max(4, Math.min(e.clientX, innerWidth - r.width - 4)) + 'px';
    menu.style.top = Math.max(4, Math.min(e.clientY, innerHeight - r.height - 4)) + 'px';
    menu.querySelector('button:not(:disabled)').focus({preventScroll: true});
  }, true);
  fileItem.onclick = () => { close(); restoreFocus(); fileCopy?.click(); };
  textItem.onclick = async () => {
    close(); restoreFocus();
    try { await navigator.clipboard.writeText(selected); toast('已复制'); }
    catch (_) { toast('无法复制到剪贴板'); }
  };
  imageItem.onclick = async () => {
    close();
    try {
      const canvas = document.createElement('canvas');
      canvas.width = image.naturalWidth; canvas.height = image.naturalHeight;
      canvas.getContext('2d').drawImage(image, 0, 0);
      const png = new Promise((resolve, reject) => {
        canvas.toBlob(blob => { if (blob) resolve(blob); else reject(new Error('Empty image')); }, 'image/png');
      });
      await navigator.clipboard.write([new ClipboardItem({'image/png': png})]);
      toast('已复制');
    } catch (_) { toast('无法复制到剪贴板'); }
  };
  pasteItem.onclick = async () => {
    close();
    const field = edit, space = S?.space?.id, currentLane = lane;
    if (!field?.isConnected) return;
    field.focus({preventScroll: true});
    const stillEditing = () => field === document.activeElement && S?.space?.id === space && lane === currentLane;
    try {
      const clipboard = navigator.clipboard;
      let text;
      if (field.matches('#input, .interjection textarea, #noteInput, .note-text') && clipboard.read) {
        const items = await clipboard.read();
        const picture = items.find(item => item.types.includes('image/png'));
        if (picture) {
          const blob = await picture.getType('image/png');
          if (!stillEditing()) return;
          const data = new DataTransfer();
          data.items.add(new File([blob], 'image.png', {type: blob.type}));
          field.dispatchEvent(new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: data}));
          return;
        }
        const plain = items.find(item => item.types.includes('text/plain'));
        if (plain) text = await (await plain.getType('text/plain')).text();
      } else text = await clipboard.readText();
      if (text && stillEditing()) document.execCommand('insertText', false, text);
    } catch (_) { toast('无法读取剪贴板，请按 Ctrl+V 粘贴。'); }
  };
  hideLifeItem.onclick = () => { close(); hideLife(); };
  showLifeItem.onclick = () => { close(); setLifeHidden(false); renderSide(); };
  menu.querySelector('[data-refresh]').onclick = () => { close(); restoreFocus(); refreshCurrentView(); };
  menu.querySelector('[data-select]').onclick = () => {
    close();
    const edit = target?.closest('textarea, input, [contenteditable="true"]');
    if (edit && typeof edit.select === 'function') { edit.focus({preventScroll: true}); edit.select(); return; }
    const scope = edit || target?.closest('.file-preview-content, #dialog, #histList, #thread') || $('thread');
    if (!scope) return;
    const range = document.createRange(); range.selectNodeContents(scope);
    const selection = getSelection(); selection.removeAllRanges(); selection.addRange(range);
  };
  document.addEventListener('pointerdown', e => { if (!menu.contains(e.target)) close(); }, true);
  document.addEventListener('scroll', close, true);
  addEventListener('resize', close); addEventListener('blur', close);
  menu.addEventListener('keydown', e => {
    if (e.key === 'Escape' || e.key === 'Tab') { close(); restoreFocus(); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      const buttons = [...menu.querySelectorAll('button:not(:disabled)')];
      const step = e.key === 'ArrowDown' ? 1 : -1;
      buttons[(buttons.indexOf(document.activeElement) + step + buttons.length) % buttons.length].focus();
    } else return;
    e.preventDefault(); e.stopPropagation();
  });
}

// ----- wiring ------------------------------------------------------------------------------------
function wire() {
  $('openHome').onclick = openHome;
  $('addMember').onclick = openMemberSettings;
  $('recheckMembers').onclick = async e => {
    const button = e.currentTarget; button.disabled = true;
    try { await act('recheck', {}); } catch (err) { toast(err.message); }
    setTimeout(() => { button.disabled = false; }, 3000);  // answers arrive one by one as status events
  };
  wireMentions();
  $('statsBtn').onclick = () => openStats();
  $('input').addEventListener('input', () => { grow(); editDraft(); previewSoon(); });
  $('input').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
  $('send').onclick = send;
  $('attach').onclick = () => $('fileInput').click();
  $('fileInput').onchange = e => { [...e.target.files].forEach(f => upload(f)); e.target.value = ''; };
  $('input').addEventListener('paste', e => {
    const files = [...(e.clipboardData && e.clipboardData.files || [])];
    if (!files.length) return;            // plain text pastes as usual
    e.preventDefault();
    let n = pending.filter(p => p.kind !== 'file').length;
    files.forEach(f => upload(f.type.startsWith('image/') && (!f.name || f.name === 'image.png') ? new File([f], pastedName(f, ++n), { type: f.type }) : f));
  });
  let depth = 0;
  const wizardOwnsDrop = () => $('firstScreen').open && $('firstScreen').classList.contains('space-wizard');
  addEventListener('dragenter', e => {
    if (wizardOwnsDrop()) return;
    if (e.target.closest?.('.interjection')) return dragDone();
    if (![...e.dataTransfer.types].some(type => type === 'Files' || type === FileCards.dragType && !onSettings())) return;
    e.preventDefault();
    depth++; $('dropzone').hidden = false;
    $('dropzone').firstElementChild.textContent = onSettings() ? '松开鼠标，装进技能和插件' : '松开鼠标，添加为附件';
    document.querySelectorAll('.plus-drop').forEach(d => d.classList.add('over'));
  });
  const dragDone = () => { depth = 0; $('dropzone').hidden = true; document.querySelectorAll('.plus-drop').forEach(d => d.classList.remove('over')); };
  addEventListener('dragleave', () => { if (--depth <= 0) dragDone(); });
  addEventListener('dragover', e => {
    e.preventDefault();
    if ([...e.dataTransfer.types].includes(FileCards.dragType)) e.dataTransfer.dropEffect = 'copy';
  });
  // Plan step 4: dropped on the settings page it is installed; in the chat a folder or an archive is asked about first.
  addEventListener('drop', async e => {
    e.preventDefault(); dragDone();
    if (wizardOwnsDrop() || e.target.closest?.('.interjection')) return;
    const space = S.space.id;
    const card = !onSettings() && e.dataTransfer.getData(FileCards.dragType);
    if (card) {
      try { await upload(await FileCards.draggedFile(card), space); }
      catch (err) { toast('拖放失败：' + err.message); }
      return;
    }
    const files = [...e.dataTransfer.files];
    const entries = [...e.dataTransfer.items].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);  // only readable during the event
    if (onSettings() && e.target.closest('#modal')) return installDropped(entries, $('dialog').dataset.settingsSpace);
    const pack = entries.filter(x => x.isDirectory || ARCHIVES.some(s => x.name.toLowerCase().endsWith(s)));
    const install = pack.length && await confirmBox('装成技能或插件？', `「${pack.map(x => x.name).join('、')}」可能是技能或插件的包。要装进设置页的列表吗？\n不装的话，压缩包照旧当附件，文件夹不能当附件。`, '装进列表', '当附件');
    const folders = entries.filter(x => x.isDirectory).map(x => x.name), packed = install ? pack.map(x => x.name) : [];
    files.filter(f => !folders.includes(f.name) && !packed.includes(f.name)).forEach(f => upload(f, space));
    if (install) installDropped(pack, space);
  });
  $('mode').onchange = async e => {
    const space = S.space.id, mode = e.target.value;
    try {
      await act('mode', { mode, space });
      if (space === S.space.id) {
        S.mode = mode; modeTitle(); renderDiscussion(); previewSoon();
        if (mode === 'discuss' && !S.discussions?.[lane]?.since) pickDiscussion();
      }
    } catch (err) { toast(err.message); }
  };
  $('discussionEdit').onclick = () => pickDiscussion(true);
  $('discussionExit').onclick = async () => {
    const space = S.space.id, tab = lane, since = S.discussions?.[tab]?.since ?? null;
    const exit = $('discussionExit');
    exit.disabled = true;
    try {
      const r = await act('discussion_exit', {space, lane: tab, since});
      if (space === S.space.id) {
        updateDiscussion(tab, null, null, r.mode);
        if (tab === lane) $('input').focus();
      }
    } catch (err) { toast(err.message); }
    finally { exit.disabled = false; }
  };
  $('workTab').onclick = () => chooseSpaceCategory('work');
  $('lifeTab').onclick = () => chooseSpaceCategory('life');
  $('sidebarToggle').onclick = () => showSidebar(!$('sidebar').classList.contains('mobile-open'));
  $('closeSidebar').onclick = $('sidebarBackdrop').onclick = () => showSidebar(false);
  matchMedia('(max-width: 560px)').addEventListener('change', e => {
    if (!e.matches && $('sidebar').classList.contains('mobile-open')) showSidebar(false);
  });
  addEventListener('keydown', e => {
    if (e.key === 'Escape' && $('sidebar').classList.contains('mobile-open') && $('modal').hidden) {
      e.preventDefault(); showSidebar(false);
    }
  });
  const searchAll = async () => {
    histView = 'all'; $('histView').value = 'all';
    $('drawer').hidden = false;
    if ($('sidebar').classList.contains('mobile-open')) showSidebar(false);
    await loadHistory(true);
    $('histSearch').focus();
  };
  $('searchBtn').onclick = $('sideSearch').onclick = () => searchAll().catch(e => toast(e.message));
  $('stopAll').onclick = () => act('stop').catch(e => toast(e.message));
  $('homePause').onclick = flipHomePause;
  wireContextMenu();
  for (const menu of [$('newSpaceMenu'), $('companionActions')]) {
    addEventListener('click', e => { if (!menu.contains(e.target)) menu.open = false; });
    menu.onkeydown = e => {
      if (e.key !== 'Escape' || !menu.open) return;
      menu.open = false;
      menu.querySelector('summary').focus();
    };
  }
  $('newSpaceMenu').querySelectorAll('[data-new-space]').forEach(button => button.onclick = () => {
    $('newSpaceMenu').open = false;
    if (S.welcome?.importing || S.welcome?.step === 4) return renderGuide().catch(guideError);
    if (S.creation?.deferred) return toast('侧栏有一次未完成的创建，请先继续。');
    if (!spacePending) creationAction('start', {kind: button.dataset.newSpace}).catch(e => toast(e.message));
  });
  $('monthlyReviewMenu').onclick = () => {
    $('companionActions').open = false;
    openMonthlyReview();
  };
  $('newGroup').onclick = () => {
    const menu = $('companionActions');
    if (!menu.open || menu.hidden) return;
    menu.open = false;
    return dialog(`<h2>新建群聊</h2>
    <div class="row"><input type="text" id="groupName" maxlength="40" placeholder="群聊名字" style="flex:1"></div>
    <p class="muted">选择至少两位陪伴成员</p>
    <div class="row">${(S.group_members || []).map(m => `<label data-i18n-skip><input type="checkbox" data-group-member value="${esc(m.id)}"> ${esc(m.label)}</label>`).join('')}</div>
    <div class="actions"><button class="ghost" data-close>取消</button><button class="primary" id="createGroup">新建群聊</button></div>`, close => {
      $('createGroup').onclick = async () => {
        const name = $('groupName').value.trim();
        const members = [...$('dialog').querySelectorAll('[data-group-member]:checked')].map(b => b.value);
        if (!name || members.length < 2) { toast('请填写名字并选择至少两位陪伴成员。'); return; }
        if (spaceBlocked()) return;
        const turn = spaceStart();
        close();
        try {
          saveDraft();
          const next = await act('space', { do: 'create_group', name, members });
          if (turn === spaceTurn) {
            await showSpace(next);
            toast('已新建群聊，原单聊和历史仍保留。');
          }
        } catch (e) { toast(e.message); }
        finally { await spaceDone(); }
      };
    });
  };
  $('renameSpace').onclick = () => { if (S.space.life !== 'single') renameSpace(S.space); };
  $('rollback').onclick = openBuilds;
  $('projectBtn').onclick = e => { e.stopPropagation(); $('projectPanel').hidden = !$('projectPanel').hidden; };
  addEventListener('click', e => { if (!e.target.closest('.project-pick')) $('projectPanel').hidden = true; });
  document.querySelector('.project-pick').addEventListener('keydown', e => {
    if (e.key === 'Escape' && !$('projectPanel').hidden) { $('projectPanel').hidden = true; $('projectBtn').focus(); }
  });
  $('historyBtn').onclick = () => { const d = $('drawer'); d.hidden = !d.hidden; if (!d.hidden) { syncHistMembers(); loadHistory(true); } };
  $('closeDrawer').onclick = () => $('drawer').hidden = true;
  $('histView').onchange = e => { histView = e.target.value; loadHistory(true); };
  $('histFiles').onclick = () => {
    histView = histView === 'files' ? $('histView').value : 'files';
    loadHistory(true);
  };
  $('histMore').onclick = () => loadHistory(false);
  $('histSearch').oninput = e => { clearTimeout(histTyping); histTyping = setTimeout(() => searchHistory(e.target.value), 250); };
  $('histSearch').onkeydown = e => { if (e.key === 'Escape' && e.target.value) { e.target.value = ''; searchHistory(''); } };
  addEventListener('keydown', e => {  // Ctrl+F while the history is open searches all of it, not only what is loaded
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f' && $('modal').hidden) {
      e.preventDefault();
      if ($('drawer').hidden || histView === 'files') {
        searchAll().then(() => $('histSearch').select()).catch(err => toast(err.message));
      } else { $('histSearch').focus(); $('histSearch').select(); }
    }
  });
  $('openSettings').onclick = () => { settingsTop = null; openSettings(true); };
  $('appUpdateBtn').onclick = () => openAppUpdate();
  $('upgradeBtn').onclick = doUpgrade;
  $('modal').addEventListener('mousedown', closeBeside);
  setInterval(checkUpgrade, 5000);  // the ping that keeps Leswi open also brings the upgrade button's state
  setInterval(() => { if (upgrade && upgrade.preparing) renderUpgrade(); }, 1000);
  addEventListener('pagehide', () => { saveDraft(true); navigator.sendBeacon('/api/do/bye?t=' + encodeURIComponent(TOKEN), '{}'); });
  // (with the tray icon, closing only hides Leswi and the members go on: nothing to warn about)
  addEventListener('beforeunload', e => { if (S && !S.tray && S.members.some(m => m.busy)) { e.preventDefault(); e.returnValue = ''; } });
}

(async function start() {
  wire();
  try {
    // read before the first side is drawn, so a hidden companion area never flashes up
    try { attentionPrefs = await act('attention_settings'); } catch (_) {}
    await refresh(); if (S.opening_notes?.length) openingNotes = {space: S.space.id, notes: S.opening_notes};
    monitorQuota(); await openDraft(S.space.id); await loadThread(); listen(); checkUpgrade(); if (S.home) loadHomePause(); $('input').focus();
    attentionPrefs = await act('attention_settings', {system_language: window.I18N?.system()}); window.I18N?.set(attentionPrefs.language); applyTheme(attentionPrefs.theme); inviteAttention();
    showFirstScreen();
    if (location.hash === '#settings') openSettings(true);
    if (location.hash === '#history') $('historyBtn').click();
    if (location.hash === '#home' && S.home) openHome();
  }
  catch (e) { note('连不上 Leswi：' + e.message, 'error'); }
})();
