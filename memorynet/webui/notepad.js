'use strict';
// The user's own notepad at the bottom of the right column (notepad.py): free text and screenshots, one notepad for
// every space. Only she sees it; nothing here goes to a member. Uses app.js's api, esc, toast, confirmBox and Viewer.
const Notepad = (() => {
  // waiting: pictures for the new note, each {src: data: URL} so the same screenshot pasted twice is two entries
  let notes = [], waiting = [];
  // Saving an existing note is keyed by its id, not by a textarea: a redraw throws the textareas away, and a timer
  // or a blur from an old one must not send words that are no longer what she sees.
  const drafts = {};  // note id -> words typed but not saved yet, kept when the list is redrawn under her
  const timers = {}, queues = {};  // note id -> pending autosave / chain of its edit requests, one at a time
  // Which reply is newer goes by the server's rev (the write count it read the notes at), never by the order the
  // requests were sent: a later request can be answered from an earlier state and arrive last.
  const edits = {};  // note id -> {rev, text} of the last edit the server took, laid over replies read before it
  let shown = 0;  // rev of the list on screen; a reply read before it is not drawn, since that list already holds it
  const call = (op, body = {}) => api('/api/do/notepad', { op, ...body });
  const picture = name => '/api/notepad/' + name + '?t=' + encodeURIComponent(TOKEN);

  function readImages(files) {
    return Promise.all([...files].filter(f => f.type.startsWith('image/')).map(f => new Promise((ok, fail) => {
      const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => fail(r.error); r.readAsDataURL(f);
    })));
  }
  const pasted = e => [...(e.clipboardData && e.clipboardData.files || [])].filter(f => f.type.startsWith('image/'));
  function grow(t) { t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight + 2, 420) + 'px'; }

  function drawWaiting() {
    $('notePending').innerHTML = waiting.map((w, i) =>
      `<span class="note-pic"><img src="${w.src}" alt="截图"><button data-unwait="${i}" title="不放这张">×</button></span>`).join('');
    $('notePending').querySelectorAll('[data-unwait]').forEach(b => b.onclick = () => { waiting.splice(+b.dataset.unwait, 1); drawWaiting(); });
  }

  function draw() {
    const list = $('noteList');
    if (!notes.length) { list.innerHTML = '<small>还没有记过东西。</small>'; return; }
    list.innerHTML = notes.map(n => `<div class="progress-card note" data-note="${esc(n.id)}">
      <textarea class="note-text" rows="1" data-i18n-skip placeholder="（空）">${esc(drafts[n.id] ?? n.text ?? '')}</textarea>
      ${(n.images || []).length ? `<div class="pics">${n.images.map(img =>
        `<span class="note-pic"><img src="${picture(img)}" alt="${esc(img)}"><button data-drop="${esc(img)}" title="删掉这张图">×</button></span>`).join('')}</div>` : ''}
      <div class="row"><small>${esc(n.updated && n.updated !== n.at ? n.at + ' · 改于 ' + n.updated.slice(-5) : n.at || '')}</small>
        <span style="flex:1"></span><button data-more title="给这条加截图">加图</button><button data-delete>删除</button></div></div>`).join('');
    list.querySelectorAll('.note').forEach(card => {
      const id = card.dataset.note, t = card.querySelector('textarea');
      grow(t);
      if (drafts[id] !== undefined) later(id);  // a draft carried over a redraw
      t.oninput = () => { drafts[id] = t.value; grow(t); later(id); };
      t.onblur = () => save(id);
      t.addEventListener('paste', async e => {
        const files = pasted(e);
        if (!files.length) return;
        e.preventDefault();
        await save(id);
        for (const image of await readImages(files)) await change('add_image', { id, image });
      });
      card.querySelector('[data-more]').onclick = () => pick(async images => { await save(id); for (const image of images) await change('add_image', { id, image }); });
      card.querySelector('[data-delete]').onclick = async () => {
        if (await confirmBox('删除这条记事', '删了就找不回来了，这条里的截图也一起删掉。', '删除')) change('delete', { id });
      };
      card.querySelectorAll('[data-drop]').forEach(b => b.onclick = () => change('drop_image', { id, name: b.dataset.drop }));
      card.querySelectorAll('.pics img').forEach(img => img.onclick = () => Viewer.open(img));
    });
  }

  function later(id) { clearTimeout(timers[id]); timers[id] = setTimeout(() => save(id), 800); }

  // Sends whatever the draft is when its turn comes, never the words a timer or a textarea held when it was set up;
  // edits of one note go one after another, so an older one can never land after a newer one.
  function save(id) {
    clearTimeout(timers[id]); delete timers[id];
    return queues[id] = (queues[id] || Promise.resolve()).then(async () => {
      const text = drafts[id], note = notes.find(n => n.id === id);
      if (text === undefined) return;
      if (!note || (note.text || '') === text) { delete drafts[id]; return; }
      try {
        edits[id] = { rev: (await call('edit', { id, text })).rev, text };
        const now = notes.find(n => n.id === id);
        if (now) now.text = text;
        if (drafts[id] === text) delete drafts[id];
      } catch (e) { toast('记事本没存上，字还留在框里：' + e.message); }
    });
  }

  async function change(op, body = {}) {
    try {
      const got = await call(op, body);
      if (got.rev < shown) return true;  // the list on screen was read later, so this change is already in it
      shown = got.rev; notes = got.notes;
      for (const n of notes) if (edits[n.id] && edits[n.id].rev > got.rev) n.text = edits[n.id].text;
      draw(); return true;
    } catch (e) { toast('记事本：' + e.message); return false; }
  }

  function pick(then) {
    const input = $('noteFile');
    input.value = '';
    input.onchange = async () => then(await readImages(input.files));
    input.click();
  }

  // Only what was sent is cleared: words typed or pictures pasted while it was saving stay in the box. A refusal
  // (too long, too many pictures) keeps everything as it was.
  let adding = false;
  async function add() {
    const t = $('noteInput');
    if (adding || (!t.value.trim() && !waiting.length)) return;
    const text = t.value, sent = waiting.slice();
    adding = true; $('noteAdd').disabled = true;
    if (await change('add', { text, images: sent.map(w => w.src) })) {
      if (t.value.startsWith(text)) t.value = t.value.slice(text.length).replace(/^\s+/, '');
      waiting = waiting.filter(w => !sent.includes(w)); drawWaiting(); grow(t);
    }
    adding = false; $('noteAdd').disabled = false;
  }

  function start() {
    const t = $('noteInput');
    if (!t) return;
    t.oninput = () => grow(t);
    t.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); add(); } });
    t.addEventListener('paste', async e => {
      const files = pasted(e);
      if (!files.length) return;
      e.preventDefault();
      waiting.push(...(await readImages(files)).map(src => ({ src }))); drawWaiting();
    });
    $('notePick').onclick = () => pick(images => { waiting.push(...images.map(src => ({ src }))); drawWaiting(); });
    $('noteAdd').onclick = add;
    change('list');
  }
  start();
  return { reload: () => change('list') };
})();
