'use strict';

// Build only inert DOM nodes. No raw HTML, external images, or desktop actions on this origin.
function inlineText(box, text) {
  const tokens = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|__([^_\n]+)__|~~([^~\n]+)~~|\*([^*\n]+)\*|\[([^\]\n]{1,300})\]\((https?:\/\/[^)\s]+)\)/g;
  let start = 0;
  for (const m of text.matchAll(tokens)) {
    box.append(text.slice(start, m.index));
    const item = element(m[1] ? 'code' : m[4] ? 'del' : m[5] ? 'em' : m[6] ? 'a' : 'strong', m.slice(1).find(Boolean));
    if (m[6]) { item.href = m[7]; item.rel = 'noopener noreferrer'; item.target = '_blank'; }
    box.append(item);
    start = m.index + m[0].length;
  }
  box.append(text.slice(start));
  return box;
}

async function copyText(text, control) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (_) {
    const area = element('textarea');
    area.value = text;
    area.readOnly = true;
    control.parentNode.append(area);
    area.select();
    try { if (!document.execCommand('copy')) throw new Error(); }
    catch (_) { control.textContent = '请手动复制下方内容'; return; }
    area.remove();
  }
  const label = control.textContent;
  control.textContent = '已复制';
  setTimeout(() => { control.textContent = label; }, 1400);
}

function codeBlock(lang, source) {
  const section = element('section', '', 'snippet');
  const head = element('div', '', 'heading');
  const copy = button('复制代码', () => copyText(source, copy));
  head.append(element('span', lang || '代码'), copy);
  const pre = element('pre'), code = element('code');
  let start = 0;
  const tokens = /("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|(\/\/[^\n]*|#[^\n]*)|\b(const|let|var|function|return|def|class|if|else|elif|for|in|while|try|catch|except|async|await|import|from|true|false|True|False|None|null|new|print|\d+)\b/g;
  if (source.length < 40000) for (const m of source.matchAll(tokens)) {
    code.append(source.slice(start, m.index), element('span', m[0], m[1] ? 'literal' : m[2] ? 'comment' : 'keyword'));
    start = m.index + m[0].length;
  }
  code.append(source.slice(start));
  pre.append(code); section.append(head, pre);
  return section;
}

function richMessage(text) {
  const box = element('div', '', 'message rich');
  const lines = text.replace(/\r\n?/g, '\n').split('\n');
  const cells = line => line.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map(s => s.trim().replace(/\\\|/g, '|'));
  for (let i = 0; i < lines.length;) {
    const line = lines[i++];
    if (!line.trim()) continue;
    const fence = line.match(/^\s*```(.*)/);
    if (fence) {
      const start = i;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) i++;
      box.append(codeBlock(fence[1].trim(), lines.slice(start, i++).join('\n')));
    } else if (line.includes('|') && lines[i]?.includes('|') && cells(lines[i]).every(v => /^:?-{2,}:?$/.test(v)) && cells(line).length === cells(lines[i]).length) {
      const frame = element('div', '', 'tableFrame'), table = element('table');
      const row = (data, tag) => {
        const tr = element('tr');
        for (const value of cells(data)) tr.append(inlineText(element(tag), value));
        table.append(tr);
      };
      row(line, 'th'); i++;
      while (lines[i]?.includes('|') && !/^\s*```/.test(lines[i])) row(lines[i++], 'td');
      frame.append(table); box.append(frame);
    } else if (/^\s*[-*+]\s+/.test(line)) {
      const list = element('ul');
      i--;
      while (/^\s*[-*+]\s+/.test(lines[i])) list.append(inlineText(element('li'), lines[i++].replace(/^\s*[-*+]\s+/, '')));
      box.append(list);
    } else {
      const heading = line.match(/^\s*(#{1,6})\s+(.*)/), quote = line.match(/^\s*>\s?(.*)/);
      box.append(inlineText(element(heading ? 'h3' : quote ? 'blockquote' : 'p'), heading?.[2] ?? quote?.[1] ?? line));
    }
  }
  return box;
}

let pageUrl;
function releasePage() {
  if (pageUrl) URL.revokeObjectURL(pageUrl);
  pageUrl = null;
}
async function showDocument(file, turn, page = 1) {
  const box = $('content');
  box.textContent = '正在生成预览…';
  try {
    const data = await request('/document', {...file, page});
    if (turn !== fileTurn || !$('preview').open) return;
    box.replaceChildren(); box.scrollTop = 0;
    if (data.kind === 'pdf') {
      releasePage();
      const bytes = Uint8Array.from(atob(data.png), c => c.charCodeAt(0));
      pageUrl = URL.createObjectURL(new Blob([bytes], {type: 'image/png'}));
      const img = element('img'); img.src = pageUrl; img.alt = '第 ' + page + ' 页';
      const nav = element('div', '', 'heading');
      const prev = button('上一页', () => showDocument(file, turn, page - 1));
      const next = button('下一页', () => showDocument(file, turn, page + 1));
      prev.disabled = page === 1; next.disabled = page >= data.pages;
      nav.append(prev, element('span', page + ' / ' + data.pages), next);
      box.append(nav, img);
    } else {
      const doc = element('section', '', 'rich');
      doc.append(element('p', 'Word 正文预览，不含图片和原始版式。', 'muted'));
      for (const [kind, content] of data.blocks) {
        if (kind !== 'table') doc.append(element(kind === 'p' ? 'p' : 'h3', content));
        else {
          const scroll = element('div', '', 'tableFrame'), table = element('table');
          for (const row of content) {
            const tr = element('tr');
            for (const value of row) tr.append(element('td', value));
            table.append(tr);
          }
          scroll.append(table); doc.append(scroll);
        }
      }
      if (data.clipped) doc.append(element('p', '文件较长，请保存查看完整内容。'));
      box.append(doc);
    }
  } catch (_) {
    if (turn === fileTurn && $('preview').open) {
      box.textContent = '暂时无法预览，可重试或保存原件。';
      box.append(button('重试', () => showDocument(file, turn, page)));
    }
  }
}

function questionCard(message, drafts) {
  const {questions, state} = message.card;
  const form = element('form', '', 'questions');
  form.setAttribute('aria-label', '答题卡');
  const open = state === 'open';
  const saved = open ? drafts.get(message.id) : null;
  const answers = questions.map((q, i) => {
    const group = element('fieldset');
    group.disabled = !open;
    group.append(element('legend', q.question + (q.multiple ? '（可多选）' : '')));
    const other = element('textarea');
    other.placeholder = '写下你的答案'; other.hidden = true; other.maxLength = 1200;
    const options = [...q.options, '其他，我自己说'].map((text, j) => {
      const label = element('label'), pick = element('input');
      pick.type = q.multiple ? 'checkbox' : 'radio'; pick.name = 'q' + i; pick.value = j;
      pick.checked = !!saved?.values[i]?.choices.includes(j);
      label.append(pick, text); group.append(label);
      return pick;
    });
    group.onchange = () => { other.hidden = !options[options.length - 1].checked; };
    other.value = saved?.values[i]?.other || '';
    group.onchange();
    group.append(other); form.append(group);
    return draft => ({choices: options.filter(o => o.checked).map(o => Number(o.value)),
      other: draft ? other.value : other.hidden ? '' : other.value.trim()});
  });
  if (!open) {
    const status = state === 'readonly' ? '无法确认这张卡来自当前项目，仅供查看。' : state === 'answered' ? '已回答' : '已过期';
    form.append(element('p', status, 'muted'));
    return form;
  }
  // Keep even temporarily hidden 'other' text, but submit only selected, trimmed answers.
  form.oninput = form.onchange = () => drafts.set(message.id, {key: JSON.stringify(message.card), values: answers.map(read => read(true))});
  const send = element('button', '提交答案', 'primary'), hint = element('p', '', 'warning');
  form.append(send, hint);
  form.onsubmit = async event => {
    event.preventDefault();
    if (send.disabled) return;
    const values = answers.map(read => read());
    if (values.some((v, i) => !v.choices.length || (v.choices.includes(questions[i].options.length) && !v.other))) {
      hint.textContent = '请答完每道题，选了其他请写下答案。'; return;
    }
    send.disabled = true;
    try {
      const result = await request('/answer', {id: message.id, answers: values});
      send.textContent = result.state === 'answered' ? '已回答' : '已过期';
    } catch (e) { hint.textContent = e.message; send.disabled = false; }
    revision = undefined;
    poll();
  };
  return form;
}

function messageActions(m) {
  const sheet = $('actions');
  const copy = button('复制消息', () => copyText(m.text, copy));
  const close = () => sheet.close();
  sheet.replaceChildren(element('strong', m.label), copy);
  if (m.member && roster.some(person => person.id === m.member)) {
    sheet.append(button('提修改意见', () => { close(); feedback(m, false); }));
  } else if (!m.member) {
    sheet.append(button('放入输入框', () => {
      close(); replaceDraft(m.text);
    }));
  }
  if (!m.member && m.text) sheet.append(button('编辑并更正', () => {
    close(); replaceDraft(m.text, '', m.id);
  }));
  sheet.append(button('从本页移除', () => {
    if (!confirm('只在此页隐藏这条消息和附件？可点恢复，刷新也会恢复。电脑原话、记忆和任务不变。')) return;
    close(); showOnPage(m.id, false);
  }), button('取消', close));
  if (!sheet.open) sheet.showModal();
}

function attachActions(node, byline, m) {
  const open = () => messageActions(m);
  const more = button('•••', open, 'more');
  more.setAttribute('aria-label', '消息操作'); byline.append(more);
  let hold, x, y;
  const stop = () => clearTimeout(hold);
  node.onpointerdown = e => {
    stop();
    if (!e.isPrimary || e.pointerType === 'mouse' || e.target.closest('button, a, form')) return;
    x = e.clientX; y = e.clientY;
    hold = setTimeout(() => { if (node.isConnected && !main.hidden) open(); }, 550);
  };
  node.onpointermove = e => { if (Math.hypot(e.clientX - x, e.clientY - y) > 9) stop(); };
  node.onpointerup = node.onpointercancel = node.onpointerleave = stop;
  // The long press starts on the article. Its release must not tap a newly opened menu item.
  node.ontouchend = e => { if ($('actions').open && e.cancelable) e.preventDefault(); };
  node.oncontextmenu = e => {
    if (e.target.closest('button, a, form') || window.getSelection()?.toString()) return;
    e.preventDefault(); stop(); open();
  };
}

// Keep the full file behind the normal authenticated preview, and only decode visible image rows.
const thumbs = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    thumbs.unobserve(entry.target);
      if (entry.target.isConnected) entry.target.loadThumb();
  }
}, {root: document.getElementById('chat')});
function fileButton(message, f) {
  const node = button(f.name, () => preview(message, f), 'file');
  if (/\.(png|jpe?g|webp|gif)$/i.test(f.name)) {
    const image = element('img'); image.alt = '';
    node.prepend(image);
    node.loadThumb = async () => {
      try {
        const blob = await request('/file', {message, index: f.index, gallery: f.gallery});
        if (!node.isConnected || !/^image\/(png|jpeg|webp|gif)$/.test(blob.type)) return;
        const url = URL.createObjectURL(blob);
        image.onload = image.onerror = () => URL.revokeObjectURL(url);
        image.src = url;
      } catch (_) { /* The file button still opens the explicit preview and any error. */ }
    };
    thumbs.observe(node);
  }
  return node;
}
