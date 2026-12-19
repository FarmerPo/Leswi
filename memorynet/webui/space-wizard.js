let activeWizard;

function wizardSteps(g, hasBio) {
  const fetchLabel = {ai: 'AI 帮我找', direct: '读会话'}[g.route] || '选文件';
  if (g.kind === 'work') return [['名字和成员', 'members'], ['导入聊天记录', 'route'],
    ...(g.route === 'skip' ? [] : [[fetchLabel, 'ai files'], ['勾选聊天', 'pick']]),
    ['头像和名字', 'crew'], ['完成', 'done']];
  return [['选成员', 'members'], ['来源', 'route'], ...(g.route === 'virtual' ?
    [['设定角色', 'persona card setting reading'], ['补导聊天', 'extra extra_files extra_pick']] :
    [[fetchLabel, 'ai files direct'], ['选聊天和人物', 'pick']]), ['角色卡', `preview${g.route === 'virtual' ? '' : ' card setting reading'}`],
    ...(hasBio ? [['生平', 'bio']] : []), ['补充说明', 'more'], ['核对', 'checking review'], ['头像和名字', 'look'],
    ['音色', 'voice'], ['完成', 'done']];
}

function renderCreation() {
  const g = S.creation;
  if (!g || g.deferred) return;
  if (!activeWizard) activeWizard = newSpaceWizard();
  return activeWizard.open(g).catch(guideError);
}

function newSpaceWizard() {
  const box = $('firstScreen');
  let g, stage, view = {}, roster = {}, dirty = false, busy = false, files = [], approval, cardEdit, lastPage;
  let checking = false, finishedLife;
  const crew = new Map();
  const life = () => g.kind === 'life';
  const virtual = () => g.route === 'virtual';
  const isOpen = () => box.open && S.creation && !S.creation.deferred && activeWizard?.open === open;
  const call = (name, body = {}) => act('import_assistant_' + name, {
    space: S.space.id, kind: life() ? 'card' : 'work', creation: true, id: stage?.id, ...body,
  });
  const page = () => checking ? 'checking' : g.page || (g.step === 4 ? 'crew' : 'members');
  const inputCard = () => stage?.cards.find(card => card.id === view.card);
  const cardPreview = card => esc(card.text.replace(/^<!-- leswi:structured-persona -->\s*/, '')
    .replace(/\s*<!-- \/leswi:structured-persona -->$/, ''));
  const hasBio = () => !!inputCard() && (virtual() ? view.wizard_way === 'persona' && !!inputCard().recognized_source
    : view.wizard_way === 'chats' && selected().length > 0);
  const rows = () => stage?.conversations || [];
  const workImport = () => g.import_results?.[g.target];
  const picked = item => view.selection?.[item.id] ?? (life() && (stage.direct_preview || !stage.from_find));
  const selected = () => rows().filter(picked);
  const ownerFor = item => [view.owners?.[item.id], item.owner, roster.work[0]].find(id => roster.work.includes(id));
  const role = item => {
    const hint = item.profile_roles || {};
    const speaker = hint.speaker || item.speakers[0];
    return {speaker, user: hint.user || item.speakers.find(name => name !== speaker) || speaker, ...view.roles?.[item.id]};
  };
  const choice = () => {
    const records = selected();
    return {conversations: records.map(item => item.id),
      roles: Object.fromEntries(records.map(item => [item.id, role(item)])),
      owners: Object.fromEntries(records.map(item => [item.id, ownerFor(item)]))};
  };
  const enoughRoles = () => selected().length > 0 && selected().every(item => {
    const {speaker, user} = role(item);
    return speaker && user && speaker !== user;
  });
  const set = changes => { view = {...view, ...changes}; dirty = true; };
  function useStage(next) {
    stage = next;
    view = {message: '', description: '', card: '', selection: {}, owners: {}, roles: {}, ...next.view};
    if (!next.cards.some(card => card.id === view.card)) view.card = '';
    dirty = false;
    if (!life() && selected().length > 1) set({selection: {[selected()[0].id]: true}});
  }
  async function saveView() {
    if (!stage || !dirty) return;
    await call('view', {...view, route: virtual() ? 'virtual' : 'records', fill_seq: stage.fill_seq || 0,
      manual_fields: [...new Set([...(stage.manual_fields || []), ...(view.manual_fields || [])])]});
    dirty = false;
  }
  async function saveCard() {
    if (!cardEdit || !inputCard()) return;
    const next = await call('edit_card', {card: view.card, ...cardEdit});
    cardEdit = null;
    useStage(next);
  }
  async function open(next) {
    g = next;
    if (!box.open) {
      box.innerHTML = '<h2 id="firstScreenTitle">继续创建空间</h2><p id="guideError" role="alert"></p>';
      box.showModal();
    }
    box.classList.add('space-wizard');
    if (g.prepared?.same_screen && life() && (!g.target || g.target !== S.space.id)) {
      await creationAction('choose', {companion: g.prepared.companion}, false);
      if (!S.creation) return;
      g = S.creation;
    }
    if (!g.page) {
      if (life() && (g.prepared || g.step === 4)) {
        if (g.appearance_pending) await creationAction('appearance', {}, false);
        if (g.target !== S.space.id) await creationAction('choose', {companion: g.prepared?.companion}, false);
        if (!S.creation) return;
        if (!g.pending_import && !g.prepared?.carry) return creationAction('finish');
        box.close();
        return openImportAssistant(S.space.id, 'life', () => creationAction('finish'), {creation: true});
      }
      if (g.target && g.target !== S.space.id) await creationAction('choose', {}, false);
      const resume = g.pending_card ? 'route' : g.target ? 'crew' : 'members';
      await creationAction('page', {page: resume, route: g.target ? (g.pending_import || g.import_results?.[g.target] ? 'files' : 'skip') : ''}, false);
      g = S.creation;
    }
    roster = {kind: g.kind, name: g.draft_name ?? g.work_name ?? '',
      work: g.draft_work || g.picked_work || g.work_choices.map(member => member.id), companion: g.draft_life || ''};
    if (g.pending_card || g.pending_import) {
      useStage(await call('open'));
      if (page() === 'crew' && g.pending_import && !selected().length && rows().length) {
        await go('pick');
        return;
      }
    }
    paint();
  }
  async function ensureStage() {
    if (!stage) useStage(await call('open'));
  }
  async function go(next, route = g.route) {
    const previous = page();
    const changedRoute = route !== g.route;
    if (changedRoute && stage && stage.state !== 'done') {
      await call('cancel');
      stage = null;
      view = {};
    } else {
      await saveView();
      await saveCard();
    }
    if (['files', 'ai', 'extra_files'].includes(previous) && previous !== next) files = [];
    approval = null;
    checking = false;
    await creationAction('page', {page: next, route, draft: roster}, false);
    g = S.creation;
    if (['files', 'direct', 'ai', 'persona', 'card', 'setting', 'extra_files'].includes(next)) {
      await ensureStage();
      set({wizard_way: view.wizard_way || ''});
      await saveView();
    }
    paint();
  }
  function run(fn, el) {
    if (busy) return;
    busy = true;
    if (el) el.disabled = true;
    Promise.resolve().then(fn).catch(error => {
      if ($('guideError')) $('guideError').textContent = error.message;
      else toast(error.message);
    }).finally(() => {
      busy = false;
      if (el?.isConnected) el.disabled = false;
    });
  }
  function bind(id, fn) { const el = $(id); if (el) el.onclick = () => run(fn, el); }
  const button = (label, id, primary = false, disabled = false) =>
    `<button type="button" id="${id}" class="${primary ? 'primary' : 'ghost'}" ${disabled ? 'disabled' : ''}>${label}</button>`;
  const next = (label = '下一步', disabled = false) => button(label, 'wizardNext', true, disabled);
  const option = (id, label, help) => `<button type="button" class="ghost wizard-choice" id="${id}"><b>${label}</b><span>${help}</span></button>`;
  function paint() {
    if (!isOpen()) return;
    const current = page();
    const steps = wizardSteps(g, hasBio() || current === 'done' && !!g.prepared?.biography_saved);
    const index = steps.findIndex(([, pages]) => pages.split(' ').includes(current));
    box.innerHTML = `<header class="import-heading"><h2 id="firstScreenTitle">${life() ? '新建陪伴区' : '新建工作区'}</h2>
      ${current !== 'done' ? button('×', 'wizardClose') : ''}</header>
      <ol class="wizard-steps">${steps.map(([label], i) =>
        `<li class="${i < index ? 'reached' : ''}" ${i === index ? 'aria-current="step"' : ''}>${label}</li>`).join('')}</ol>
      <section id="wizardBody"></section><p class="muted" id="guideError" role="alert"></p><div class="actions" id="wizardFooter"></div>`;
    $('wizardClose')?.setAttribute('aria-label', '关闭');
    const close = () => {
      closeCreation(async () => {
        if (busy) throw new Error('请等当前操作完成。');
        if (files.length) await readFiles(files, false);
        await saveView();
        await saveCard();
        const names = Object.fromEntries([...crew].map(([id, own]) => [id, own.name]));
        await creationAction('page', {page: checking ? 'more' : current, draft: roster, crew_names: names}, false);
        checking = false;
      });
      $('creationClose')?.addEventListener('close', () => { if (checking) paint(); }, {once: true});
    };
    if ($('wizardClose')) $('wizardClose').onclick = () => { if (!busy) close(); };
    box.oncancel = e => { e.preventDefault(); if (current !== 'done') close(); };
    screens[current]();
    lastPage = current;
  }
  function screen(html, buttons, back) {
    $('wizardBody').innerHTML = html;
    $('wizardFooter').innerHTML = (back ? button('上一步', 'wizardBack') : '') + (buttons || '');
    if (back) bind('wizardBack', back);
  }
  async function update(action, body) {
    await ensureStage();
    await saveView();
    useStage(await call(action, body));
    paint();
    if (stage.state === 'running' || stage.state === 'waiting') poll();
  }
  let polling = false;
  function poll() {
    if (polling) return;
    polling = true;
    setTimeout(async () => {
      polling = false;
      if (!isOpen() || !['running', 'waiting'].includes(stage?.state)) return;
      try {
        const next = await call('status');
        if (!isOpen() || !['running', 'waiting'].includes(stage?.state)) return;
        if (next.state === stage.state) {
          stage = next;
          const progress = $('wizardReading');
          if (progress) progress.textContent = draftReadingStatus(stage.draft_progress);
          const bar = $('wizardReadingBar');
          if (bar && stage.draft_progress?.total) bar.value = stage.draft_progress.done;
          poll();
        } else {
          useStage(next);
          paint();
        }
      } catch (e) { if ($('guideError')) $('guideError').textContent = e.message; }
    }, 800);
  }
  async function readFiles(pickedFiles, advance = true, upload = false) {
    await ensureStage();
    for (const [index, file] of pickedFiles.entries()) {
      if (!(file instanceof File)) continue;
      const query = new URLSearchParams({space: S.space.id, stage: stage.id, name: file.name});
      const response = await fetch('/api/import-drop?' + query, {method: 'POST', headers: {'X-Leswi-Token': TOKEN}, body: file});
      const picked = await response.json();
      if (!response.ok) throw new Error(picked.error || '没能读取拖入的文件，请重试。');
      pickedFiles[index] = picked;
    }
    await update('files', {files: pickedFiles, card_file: upload});
    files = [];
    if (!advance) return;
    if (upload && stage.cards.length) {
      set({card: stage.cards[0].id, wizard_way: 'upload'});
      await go(virtual() ? 'extra' : 'preview');
    } else if (!upload && rows().length) await go(virtual() ? 'extra_pick' : 'pick');
    else paint();
  }
  function directPanel(selection, showBoth, blocked) {
    return importDirectControls(stage?.direct, view.direct_query, showBoth, blocked) +
      importDirectCatalog(stage?.direct_catalog, selection, blocked) +
      (stage?.direct_catalog ? '<p id="wizardDirectLimit" role="status" hidden></p>' : '') +
      (stage?.direct_preview && !rows().length ? '<p>没有可预览的聊天，可以换一批会话再试。</p>' + importWarnings(stage) : '');
  }
  function wireDirect(selection, blocked) {
    wireImportDirect($('wizardBody'), selection, blocked,
      query => set({direct_query: query}), picks => set({direct_picks: picks}));
    const input = $('importWho'), catalog = $('importDirectCatalog');
    if (catalog) {
      const empty = $('importDirectEmpty'), limit = $('wizardDirectLimit');
      const emptyText = () => {
        empty.textContent = input.value.trim() ? '没有匹配的会话。' : '没有读到会话，请确认已登录，或换个平台再试。';
      };
      const filter = input.oninput;
      input.oninput = event => { filter(event); emptyText(); };
      emptyText();
      const change = catalog.onchange;
      catalog.onchange = event => {
        const exceeded = event.target.matches('[data-direct-pick]') && event.target.checked && selection.size >= 30;
        change(event);
        limit.hidden = !exceeded;
        limit.textContent = exceeded ? '每批最多勾选 30 个会话，请先取消一个再勾选。' : '';
      };
    }
    async function read(action, body, status) {
      const controls = [...$('wizardBody').querySelectorAll('#importWechatBox :enabled, #importDirectCatalog :enabled')];
      controls.forEach(el => el.disabled = true);
      $('guideError').textContent = status;
      try {
        await update(action, body);
        if (action === 'files' && rows().length) await go('pick');
      } finally {
        controls.forEach(el => { if (el.isConnected) el.disabled = false; });
      }
    }
    bind('importWechat', () => read('catalog', {direct: 'wechat'}, '正在读取微信会话…'));
    bind('importQQ', () => read('catalog', {direct: 'qq'}, '正在读取 QQ 会话…'));
    bind('importDirectPreview', () => read('files', {direct: stage.direct_catalog.platform, direct_selection: [...selection]},
      '正在准备所选会话的预览…'));
    bind('importDirectBack', () => update('clear_catalog'));
  }
  function drafting(message, way) {
    const body = {message, conversations: way === 'chats' ? choice().conversations : [],
      roles: way === 'chats' ? choice().roles : {}, dialogue_turn: way === 'persona'};
    if (way === 'persona' && inputCard()) body.card = view.card;
    return draft(body, way);
  }
  async function draft(body, way) {
    set({wizard_way: way});
    await saveView();
    const estimate = await call('draft_estimate', body);
    approval = {body: {...body, confirmation: estimate.confirmation}, info: estimate};
    // A few written lines cost one small request; its own button already says to draft, so no second confirmation.
    if (estimate.approved || way === 'setting') return approve();
    paint();
  }
  async function approve() {
    const body = approval.body;
    approval = null;
    if (body.dialogue_turn) set({message: ''});
    await update('draft', body);
    if (page() !== 'persona') await go('reading');
  }
  function wireApproval() {
    if (!approval) return;
    $('wizardBody').insertAdjacentHTML('beforeend', `<section class="review-item"><b>确认读取用量</b>
      <p>${esc(importDraftUsage(approval.info))}</p><div class="row">${button('确认并开始起草', 'wizardApprove', true)}
      ${button('暂不读取', 'wizardLater')}</div></section>`);
    bind('wizardApprove', approve);
    bind('wizardLater', () => { approval = null; paint(); });
  }
  function chat(persona) {
    const waiting = stage && ['running', 'waiting'].includes(stage.state);
    const intro = persona ? '想要个什么样的角色？自己编的就说说 TA 的样子、性格、和你的关系。原著角色或真实存在的人，说名字和出处就行，档案我来做。' :
      life() ? '想带来和谁的聊天？说个名字或者在哪个软件聊的就行，比如「微信里和林穗的聊天」。' :
        '想带来哪些聊天？比如「上个月和 GPT 聊插件的记录」，或者「下载文件夹里的 Claude 导出」。';
    const turn = ({role, text}) => `<div class="import-turn ${role === 'user' ? 'mine' : ''}"><p data-i18n-skip>${esc(text)}</p></div>`;
    const search = !persona && stage?.search;
    const catalog = !persona && life() && stage?.direct_catalog;
    const showDirect = !persona && life() && (stage?.direct || catalog || (stage?.direct_preview && !rows().length));
    const directPicks = new Set(view.direct_picks || []);
    const card = persona && inputCard();
    const question = !persona && stage?.fill_question;
    const netWhy = stage?.web_disabled || '';
    const examples = [['自己编的', '一个叫阿遥的温柔学姐，比我大两岁，说话慢慢的，喜欢养猫'], ['原著角色', '《三体》里的程心']];
    screen(`${persona ? `<div class="row"><span>说什么都行，想改哪里直接说</span>
        ${button(stage?.looked_up ? '再联网查' : '联网查', 'wizardWeb', false, waiting || !!netWhy)}
        ${button('跳过，自己写或上传角色卡', 'wizardManual', false, waiting)}</div>
      ${waiting || netWhy || stage?.lookup_note ? `<p class="muted" role="status">${esc(stage?.wizard_job === 'wizard_lookup' && waiting ? '正在查公开资料……' : netWhy || stage.lookup_note)}</p>` : ''}
      ${!stage?.dialogue?.length ? `<div class="row">${examples.map(([label], i) => button('例：' + label, 'wizardExample' + i, false, waiting || !stage?.helper)).join('')}</div>` : ''}` : ''}
      <div class="import-dialogue" role="log">${turn({text: intro})}${(stage?.dialogue || []).map(turn).join('')}
      ${waiting ? `<p role="status" id="wizardReading">${stage.draft_progress ? draftReadingStatus(stage.draft_progress) : 'AI 正在整理…'}</p>` : ''}
      ${card ? `<div class="review-item"><b data-i18n-skip>${esc(card.name)}</b><p class="wizard-card" data-i18n-skip>${cardPreview(card)}</p>
        ${card.recognized_source ? `<p>出处 · ${esc(card.recognized_source)}</p>` : '<p class="muted">生平：没认出出处，不写。</p>'}</div>` : ''}</div>
      ${search ? `<section class="review-item"><b>我先在这几个文件夹里找，可以吗？</b><ul>${search.folders.map(folder =>
        `<li data-i18n-skip>${esc(folder)}</li>`).join('')}</ul><div class="row">${button('同意搜索', 'wizardFind', true)}
        ${button('选择其他文件夹', 'wizardSearchFolder')}${button('不用了', 'wizardDeny')}</div></section>` : ''}
      ${showDirect ? directPanel(directPicks, false, waiting) : ''}
      ${question && !waiting && !catalog ? `<section class="review-item"><p data-i18n-skip>${esc(question.text)}</p>
        ${question.answers.map((answer, index) => `<button type="button" class="ghost" data-wizard-answer="${index}" data-i18n-skip>${esc(answer)}</button>`).join('')}</section>` : ''}
      ${!persona && stage?.can_undo_fill && !waiting ? button('撤销自动填写', 'wizardUndo') : ''}
      ${stage?.state === 'failed' || !stage?.helper ? `<p role="status">${esc(stage?.helper ? stage.reply : '请先连接一位可用的成员。')}</p>` : ''}
      <div class="import-composer"><textarea id="wizardMessage" rows="2" maxlength="2000"
        placeholder="${persona ? '描述 TA，或者说名字和出处…' : '跟 AI 说想带来什么…'}" ${waiting || search || catalog || !stage?.helper ? 'disabled' : ''}>${esc(view.message || '')}</textarea>
        ${button('发送', 'wizardSend', true, waiting || !!search || !!catalog || !view.message?.trim())}</div>`,
      next(persona ? '做好了，下一步' : '看找到的聊天', waiting || (persona ? !card : !!catalog || !rows().length)), () => go('route'));
    const message = $('wizardMessage');
    const send = $('wizardSend');
    message.oninput = () => { set({message: message.value}); send.disabled = !message.value.trim(); };
    message.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send.click(); } };
    function ask(text) {
      if (life()) set({direct_query: null});
      return update('ask', {message: text, conversations: []});
    }
    bind('wizardSend', () => persona ? drafting(message.value, 'persona') : ask(message.value));
    if (persona) {
      bind('wizardManual', () => { set({card: '', wizard_way: ''}); return go('card'); });
      bind('wizardNext', () => go('extra'));
      bind('wizardWeb', () => update('wizard_lookup'));
      examples.forEach(([, value], i) => bind('wizardExample' + i, () => {
        message.value = value;
        message.oninput();
        message.focus();
      }));
    } else {
      if (showDirect) wireDirect(directPicks, waiting);
      bind('wizardFind', async () => { await update('find', {search_id: search.id}); });
      bind('wizardSearchFolder', () => update('search_folder', {search_id: search.id}));
      bind('wizardDeny', () => update('decline_search'));
      bind('wizardNext', () => go('pick'));
      bind('wizardUndo', () => update('undo_fill'));
      for (const answer of $('wizardBody').querySelectorAll('[data-wizard-answer]')) {
        answer.onclick = () => run(() => ask(question.answers[+answer.dataset.wizardAnswer]), answer);
      }
    }
    wireApproval();
    if (waiting) poll();
    const log = $('wizardBody').querySelector('[role="log"]');
    log.scrollTop = log.scrollHeight;
    if (page() !== lastPage && !message.disabled) message.focus();
  }
  function records(extra = false) {
    if (!life() && stage?.state === 'done') {
      screen('<p>导入已完成。</p>', next());
      bind('wizardNext', saveWorkImport);
      return;
    }
    const members = g.work_choices.filter(m => roster.work.includes(m.id));
    const options = (names, key) => names.map(({id, label}) =>
      `<option value="${esc(id)}" ${id === key ? 'selected' : ''} data-i18n-skip>${esc(label)}</option>`).join('');
    screen(`<p>${life() ? (extra ? '勾选你和 TA 聊过的那几段，在 AI 里聊的、真人之间聊的都行，会补进 TA 的记忆。' : '勾选要带进来的聊天。') +
      '勾上以后确认一下谁是 TA、谁是你。' : '外部聊天记录一般是你和一位 AI 一对一聊的，选一段就行，再看它归给哪位成员。'}</p>
      ${stage?.direct_preview ? importWarnings(stage) : ''}
      ${rows().map(item => {
        const {id, title, messages, source, time_span, sample} = item;
        const names = item.speakers.map(name => ({id: name, label: name}));
        const people = role(item);
        return `<section class="review-item"><label><input type="${life() ? 'checkbox' : 'radio'}" name="wizard-pick" data-wizard-pick="${esc(id)}"
          ${picked(item) ? 'checked' : ''}><b data-i18n-skip>${esc(title)}</b></label>
          <p class="muted">${asWritten(source)} · <span>${messages} 条消息</span> · ${asWritten(time_span.join(' — '))}</p>
          <details><summary>看几句原话</summary>${sample.map(line =>
            `<p data-i18n-skip><b>${esc(line.speaker)}</b> ${esc(line.text)}</p>`).join('')}</details>
          ${picked(item) ? (life() ? `<div class="row"><label>TA 是 <select data-role="speaker" data-chat="${esc(id)}">${options(names, people.speaker)}</select></label>
            <label>你是 <select data-role="user" data-chat="${esc(id)}">${options(names, people.user)}</select></label></div>` :
            `<div class="row"><label>归到 <select data-wizard-owner="${esc(id)}">${options(members, ownerFor(item))}</select></label>
              <span class="muted">AI 按聊天对象猜的，不对就改</span></div>`) : ''}</section>`;
      }).join('')}<p id="wizardClash" class="muted" hidden>同一段里 TA 和你不能是同一个人。</p>`,
      next(life() ? '下一步' : '确认导入'), () => go(extra ? 'extra_files' : g.route));
    const check = () => {
      const selectedHere = selected();
      $('wizardNext').disabled = life() ? !enoughRoles() : selectedHere.length !== 1;
      $('wizardClash').hidden = !life() || !selectedHere.length || enoughRoles();
    };
    const manual = key => [...(view.manual_fields || []), key];
    for (const el of $('wizardBody').querySelectorAll('[data-wizard-pick]')) el.onchange = () => {
      const id = el.dataset.wizardPick;
      set({selection: life() ? {...view.selection, [id]: el.checked} : {[id]: true},
        manual_fields: life() ? manual('selection/' + id) : rows().map(item => 'selection/' + item.id)});
      paint();
    };
    for (const el of $('wizardBody').querySelectorAll('[data-role]')) el.onchange = () => {
      const item = rows().find(row => row.id === el.dataset.chat);
      set({roles: {...view.roles, [item.id]: {...role(item), [el.dataset.role]: el.value}},
        manual_fields: manual('roles/' + item.id + '/' + el.dataset.role)});
      check();
    };
    for (const el of $('wizardBody').querySelectorAll('[data-wizard-owner]')) el.onchange = () =>
      set({owners: {...view.owners, [el.dataset.wizardOwner]: el.value}, manual_fields: manual('owners/' + el.dataset.wizardOwner)});
    check();
    bind('wizardNext', life() ? () => go(extra ? 'preview' : 'card') : saveWorkImport);
  }
  async function saveWorkImport() {
    await ensureStage();
    await saveView();
    if (!g.target) {
      await creationAction('choose', roster, false);
      g = S.creation;
    }
    if (stage.state !== 'done') useStage(await call('confirm', choice()));
    const result = await call('finish');
    g.import_results = {...g.import_results, [g.target]: result};
    delete g.pending_import;
    stage = null;
    view = {};
    if (page() === 'pick') {
      g.page = 'route';
      paint();
    }
  }
  const beforeCard = () => virtual() && selected().length ? 'extra_pick' : virtual() ? 'extra' :
    view.wizard_way === 'setting' ? 'setting' : 'card';
  const beforeMore = () => hasBio() ? 'bio' : 'preview';
  async function startBio() {
    await go('bio');
    await update('wizard_bio', choice());
  }
  async function completeLife() {
    if (!finishedLife) {
      await saveView();
      await saveCard();
      if (stage.state !== 'done') useStage(await call('confirm', {...choice(), card: view.card, world_accepted: view.world_accepted}));
      finishedLife = await call('finish', {voice_step: true});
    }
    await creationAction('choose', {companion: finishedLife.companion}, false);
    if (S.creation && S.creation.target !== S.space.id) throw new Error('请再点「确定」进入已创建的陪伴区。');
    g = S.creation;
    if (g) paint();
  }
  function imagePreview(id, index) {
    const image = $(id);
    call('wizard_image', {index}).then(({src}) => { if (image.isConnected) image.src = src; }).catch(e => {
      if (image.isConnected) guideError(e);
    });
  }
  async function addImages(files, avatar = false) {
    for (const image of files) {
      if (image.size > 5 * 1024 * 1024) throw new Error('请选择 5 MB 以内的 PNG 或 JPG 图片。');
      await update('reference', {file: await readOriginalFile(image), avatar});
    }
  }
  const screens = {
    members() {
      const noMembers = !g.work_choices.length;
      screen(`<p>${life() ? '陪伴区是一对一的。选一位成员来陪你。' : '给工作区起个名字，再勾选要加进来的成员。'}</p>
        ${life() ? '' : `<label>名字 <input id="wizardName" type="text" maxlength="40" placeholder="比如：Leswi 开发" value="${esc(roster.name)}"></label><p>成员（可多选）</p>`}
        <div class="guide-members wizard-members">${g.work_choices.map(m =>
          `<label class="guide-member"><input type="${life() ? 'radio' : 'checkbox'}" value="${esc(m.id)}" name="wizard-member"
            ${(life() ? roster.companion === m.id : roster.work.includes(m.id)) ? 'checked' : ''}>
            ${avatar(m.id, 28)} <b data-i18n-skip>${esc(m.label)}</b></label>`).join('')}</div>
        ${life() ? '<p class="muted">选的是背后用哪位 AI。名字、性格后面由角色卡定，头像和名字最后一步还能换。</p>' : ''}
        ${!life() && g.onboarding ? '<p id="wizardFolder" class="muted"></p>' : ''}`,
        (!life() && S.hidden_default ? button('找回默认工作区', 'wizardRestore') : '') + next(),
        g.onboarding ? () => creationAction('cancel') : null);
      const sync = () => {
        const checked = [...$('wizardBody').querySelectorAll('[name="wizard-member"]:checked')].map(el => el.value);
        if (life()) roster.companion = checked[0] || '';
        else { roster.name = $('wizardName').value; roster.work = checked; }
        if ($('wizardFolder')) $('wizardFolder').textContent = '项目文件夹：' + (S.welcome?.folder ||
          (S.welcome?.folder_root + '\\' + (roster.name.trim() || '…')));
        $('wizardNext').disabled = life() ? !roster.companion : !roster.name.trim() || !checked.length && !noMembers;
      };
      $('wizardBody').oninput = sync;
      sync();
      bind('wizardNext', () => go('route'));
      bind('wizardRestore', () => creationAction('restore'));
    },
    route() {
      const imported = workImport();
      const count = imported?.chat_count ?? imported?.saved ?? 0;
      const followUp = imported ?
        `${count ? `<p>已导入 ${count} 段。</p>` : ''}${imported.saved ? '' : '<p>这段聊天已导入过。</p>'}<p>还要导入下一段聊天吗？</p>` : '';
      screen(`${life() ? '<p>TA 是谁？和 TA 聊过的话，把聊天带过来，角色卡照着聊天写；没有聊过，就和 AI 一起设定一个。</p><p class="muted">和 TA 聊过</p>' :
        followUp || '<p>要把以前的 AI 聊天记录带进来吗？</p>'}
        ${option('wizardFiles', '导入文件', life() ? '导出的聊天文件' : 'Codex、GPT、Claude 等导出的聊天')}
        ${life() ? '' : '<p class="muted">也可以请你电脑上的 AI 找出要带来的聊天，按「发言人：内容」整理成 TXT，再导入。</p>'}
        ${life() ? option('wizardDirect', '直接从微信或 QQ 读', '从电脑版微信或 QQ 选会话') : ''}
        ${option('wizardAI', 'AI 帮我', life() ? '告诉 AI 你想带来哪段聊天' : '不知道文件在哪，直接跟 AI 说，它帮你找')}
        ${life() ? '<p class="muted">没聊过</p>' + option('wizardVirtual', '虚拟角色（我来设定）', '自己编的，或者原著角色、真实存在的人。和 AI 聊几句，它来做角色卡') :
          option('wizardSkip', '跳过', '以后可以在设置里再导')}`, '', g.target && !life() ? null : () => go('members'));
      bind('wizardFiles', () => go('files', 'files'));
      bind('wizardDirect', () => go('direct', 'direct'));
      bind('wizardAI', () => go('ai', 'ai'));
      bind('wizardVirtual', () => go('persona', 'virtual'));
      bind('wizardSkip', () => go('crew', 'skip'));
    },
    direct() {
      const picks = new Set(view.direct_picks || []);
      screen(directPanel(picks, true, false), !stage?.direct_catalog && rows().length ? next('查看已预览的聊天') : '',
        () => go('route'));
      wireDirect(picks, false);
      bind('wizardNext', () => go('pick'));
    },
    files() {
      const extra = page() === 'extra_files';
      screen(`<p>${extra ? '选择想带过来的聊天记录文件。' : '选择已导出的聊天文件。'}</p>
        <div class="wizard-drop" id="wizardDrop"><div class="muted">拖到这里，或点下方选择文件。</div><div class="muted">${extra ? 'ChatGPT、Claude、SillyTavern、Telegram、WhatsApp 等导出，JSON、TXT…' :
          life() ? 'Telegram、WhatsApp 等导出，JSON、TXT…' : 'ChatGPT、Claude、Codex、Gemini 导出，JSON、TXT…'}</div>
          ${button('选择文件', 'wizardChoose')}</div>
        ${files.map(file => `<div data-i18n-skip>${esc(file.name)}</div>`).join('')}
        ${stage ? importWarnings(stage) : ''}
        ${stage?.can_identify && stage.helper ? button('让 AI 辨认格式', 'wizardIdentify') : ''}
        ${stage?.state === 'running' ? '<p role="status">正在辨认格式…</p>' : ''}`,
        next('读取', stage?.state === 'running' || !files.length && !rows().length), () => go(extra ? 'extra' : 'route'));
      const drop = $('wizardDrop');
      drop.ondragover = e => {
        e.preventDefault();
        if (!busy && e.dataTransfer.types.includes('Files')) {
          e.dataTransfer.dropEffect = 'copy';
          drop.classList.add('over');
        }
      };
      drop.ondragleave = e => { if (!drop.contains(e.relatedTarget)) drop.classList.remove('over'); };
      drop.ondrop = e => {
        e.preventDefault();
        drop.classList.remove('over');
        const selected = [...e.dataTransfer.files];
        const folder = [...e.dataTransfer.items].some(item => item.webkitGetAsEntry?.()?.isDirectory);
        run(() => {
          if (!selected.length || folder || selected.some(file => !/\.(jsonl?|txt|csv|zip)$/i.test(file.name)))
            throw new Error('请拖入 JSON、JSONL、TXT、CSV 或 ZIP 聊天文件。');
          if (selected.length > 6) throw new Error('一次最多选择 6 份聊天导出文件。');
          files = selected;
          paint();
        });
      };
      bind('wizardChoose', async () => {
        const picked = await pickChatSources(act);
        if (picked.length) { files = picked; paint(); }
      });
      bind('wizardNext', () => files.length ? readFiles(files) : go(extra ? 'extra_pick' : 'pick'));
      bind('wizardIdentify', () => update('identify'));
      if (stage?.state === 'running') poll();
    },
    extra_files() { screens.files(); },
    ai() { chat(false); },
    persona() { chat(true); },
    pick() { records(); },
    extra_pick() { records(true); },
    card() {
      screen(`<p>陪伴区要有一张角色卡，写着 TA 是谁、怎么说话。这一步不能跳过。</p>
        ${!virtual() && selected().length ? option('wizardAnalyze', '根据聊天分析', 'AI 读完勾选的聊天，照着写角色卡（推荐）') : ''}
        ${option('wizardUpload', '上传角色卡', '已有 PNG 或 JSON 角色卡')}
        ${option('wizardSetting', '写设定', '写几句，AI 补成角色卡')}
        ${stage ? importWarnings(stage) : ''}`, inputCard() ? next('查看角色卡') : '', () => go(virtual() ? 'persona' : 'pick'));
      bind('wizardAnalyze', () => drafting('', 'chats'));
      bind('wizardUpload', async () => {
        const picked = await pickChatSources(act, {cards_only: true});
        if (picked.length) await readFiles(picked, true, true);
      });
      bind('wizardSetting', () => go('setting'));
      bind('wizardNext', () => go(virtual() ? 'extra' : 'preview'));
      wireApproval();
    },
    setting() {
      screen(`<p>写下 TA 的名字、性格、你们是什么关系。几句话就够，AI 会补成完整角色卡。</p>
        <textarea id="wizardSettingText" rows="8" maxlength="2000" placeholder="比如：林穗，26 岁，我的同事，说话直，爱吃面……">${esc(view.description)}</textarea>`,
        next('生成角色卡', !view.description?.trim()), () => go('card'));
      $('wizardSettingText').oninput = e => {
        set({description: e.target.value});
        $('wizardNext').disabled = !view.description.trim();
      };
      bind('wizardNext', () => drafting(view.description, 'setting'));
    },
    extra() {
      screen('<p>角色卡做好了。有想让 TA 记得的聊天吗？带过来的话，TA 会记得里面聊过的事。</p>' +
        option('wizardExtra', '导入聊天记录', '什么聊天都行：和 AI 的对话，或者真实的聊天记录') +
        option('wizardNoExtra', '不用了', '以后也能再导'), '', () => go(view.wizard_way === 'persona' ? 'persona' : 'card'));
      bind('wizardExtra', () => go('extra_files'));
      bind('wizardNoExtra', () => {
        set({selection: Object.fromEntries(rows().map(item => [item.id, false]))});
        return go('preview');
      });
    },
    reading() {
      const card = inputCard();
      const back = () => go(view.wizard_way === 'setting' ? 'setting' : 'card');
      if (stage && ['running', 'waiting'].includes(stage.state)) {
        const {done, total} = stage.draft_progress || {};
        screen(`<p>${selected().length ? '正在读完选中的聊天，再起草角色卡。聊天多的话要几分钟，可以关掉窗口选「最小化」。' :
          '正在照你写的设定起草角色卡……'}</p>
          <progress id="wizardReadingBar" aria-label="读取进度" ${total ? `max="${total}" value="${done}"` : ''}></progress>
          <p role="status" id="wizardReading">${draftReadingStatus(stage.draft_progress)}</p>`);
        poll();
        return;
      }
      if (card && stage.state === 'review') {
        screen('<p role="status">角色卡做好了。</p>');
        go(virtual() ? 'extra' : 'preview').catch(e => { $('guideError').textContent = e.message; });
      } else {
        screen(`<p role="status">${esc(stage?.reply || '还没有角色卡。请返回上一步。')}</p>`, '', back);
      }
    },
    preview() {
      const card = inputCard();
      if (!card) {
        screen(`<p role="status">${esc(stage?.reply || '还没有角色卡。请返回上一步。')}</p>`, '', () => go(beforeCard()));
        return;
      }
      if (stage.state === 'done') {
        screen('<p>角色资料已保存。</p>', next('继续'));
        bind('wizardNext', completeLife);
        return;
      }
      screen(`<section class="review-item"><b data-i18n-skip>${esc(card.name)}</b><p class="wizard-card" data-i18n-skip>${cardPreview(card)}</p>
        ${!hasBio() ? '<p class="muted">生平：没认出出处，不写。</p>' : ''}</section>`, next(), () => go(beforeCard()));
      bind('wizardNext', () => hasBio() ? startBio() : go('more'));
    },
    bio() {
      const profile = inputCard()?.biography;
      const waiting = stage.state === 'running';
      if (waiting || !profile || stage.state === 'failed' && stage.wizard_job === 'wizard_bio') {
        screen(`<p role="status">${waiting ? '正在写生平，整理大事、关系和记忆……' : esc(stage.reply || '准备整理生平。')}</p>
          ${waiting ? '<progress aria-label="正在写生平"></progress>' : ''}`, waiting ? '' : next('重试'),
        waiting ? null : () => go('preview'));
        bind('wizardNext', () => update('wizard_bio', choice()));
        if (waiting) poll();
        return;
      }
      const fields = [['title', '标题'], ['text', '内容'], ['reference', '来源说明'],
                      ['start', '时间'], ['people', '在场的人'], ['impact', '留下的影响']];
      const entry = row => {
        const details = row.kind === 'events' ? fields : fields.slice(0, 3);
        return `<li class="review-item"><b data-i18n-skip>${esc(row.title)}</b>
          ${row.start ? `<span class="muted" data-i18n-skip> · ${esc(row.start)}</span>` : ''}
          <p class="wizard-card" data-i18n-skip>${esc(row.text)}</p>
          ${row.people ? `<p class="muted">在场的人：<span data-i18n-skip>${esc(row.people)}</span></p>` : ''}
          ${row.impact ? `<p class="muted">留下的影响：<span data-i18n-skip>${esc(row.impact)}</span></p>` : ''}
          ${row.review ? '<p class="muted">关联的条目改过，这条需要再核对。</p>' : ''}
          <details><summary>修改条目</summary><form data-bio-edit="${esc(row.id)}">${details.map(([key, label]) =>
            `<label>${label}<textarea name="${key}" maxlength="${biographyFieldMax(profile, row, key)}" rows="${key === 'text' ? 3 : 1}"
              ${key === 'title' || key === 'text' ? 'required' : ''} data-i18n-skip>${esc(row[key])}</textarea></label>`).join('')}
            <button type="submit" class="ghost">保存</button></form></details>
          <button type="button" class="ghost" data-bio-remove="${esc(row.id)}">删</button></li>`;
      };
      screen([['background', '底子'], ['events', '大事件时间线'], ['relationships', '关系'], ['memories', '原生记忆']].map(([kind, title]) => {
        const rows = profile.entries.filter(row => row.kind === kind);
        return `<h3>${title}</h3>${rows.length ? `<ol class="wizard-biography">${rows.map(entry).join('')}</ol>` : '<p class="muted">暂无条目。</p>'}`;
      }).join(''), next(), () => go('preview'));
      const edit = (entry, fields) => update('biography_edit', {card: view.card, entry, revision: profile.revision, ...fields});
      for (const form of $('wizardBody').querySelectorAll('[data-bio-edit]')) form.onsubmit = e => {
        e.preventDefault();
        run(() => edit(form.dataset.bioEdit, Object.fromEntries(new FormData(form))), form.querySelector('button'));
      };
      for (const el of $('wizardBody').querySelectorAll('[data-bio-remove]')) {
        el.onclick = () => run(() => edit(el.dataset.bioRemove, {remove: true}), el);
      }
      bind('wizardNext', () => go('more'));
      if (stage.state === 'failed') $('guideError').textContent = stage.reply;
    },
    more() {
      screen(`<p>还有想补充的吗？没有就直接点「下一步」。</p>
        <label>补充说明<textarea id="wizardMore" rows="8" maxlength="2000">${esc(view.more)}</textarea></label>
        ${!hasBio() ? '<p class="muted">AI 不会替 TA 编过去。想让 TA 记得以前的事，可以写在这里。</p>' : ''}
        ${stage?.state === 'failed' && stage.wizard_job === 'wizard_check' ? `<p role="status">${esc(stage.reply)}</p>` : ''}`,
      next(), () => go(beforeMore()));
      $('wizardMore').oninput = e => set({more: e.target.value});
      bind('wizardNext', async () => {
        await saveView();
        checking = true;
        try {
          if (stage.state === 'running' && stage.wizard_job === 'wizard_check') paint();
          else await update('wizard_check');
        } catch (e) {
          checking = false;
          paint();
          throw e;
        }
      });
    },
    checking() {
      screen('<p role="status">核对中……（由 AI 帮忙核对）</p><progress aria-label="核对中"></progress>');
      if (stage.state === 'running') { poll(); return; }
      if ($('creationClose')) return;
      if (stage.state === 'failed') { checking = false; paint(); return; }
      if (stage.wizard_review?.more !== (view.more || '').trim()) {
        update('wizard_check').catch(e => { checking = false; paint(); guideError(e); });
        return;
      }
      go('review').catch(e => { checking = false; paint(); guideError(e); });
    },
    review() {
      const card = inputCard();
      const review = stage?.wizard_review;
      if (!card || !review) {
        screen('<p>请先核对角色资料。</p>', '', () => go('more'));
        return;
      }
      const warnings = card.world_warnings || [];
      const draft = cardEdit || card;
      const checks = view.review_id === review.id ? view.checks : review.checks;
      const references = stage.references || [];
      screen(`<p>AI 核对好了。看一眼，不对的地方直接改。</p><h3>角色卡</h3>
        <label>名字 <input id="wizardCardName" maxlength="60" value="${esc(draft.name)}"></label>
        <label>正文<textarea id="wizardCardText" rows="8">${esc(draft.text)}</textarea></label>
        <h3>核对结果</h3>${checks.map((line, i) => `<textarea aria-label="核对结果 ${i + 1}" rows="2" maxlength="500" data-check="${i}">${esc(line)}</textarea>`).join('')}
        <section class="wizard-references"><h3>角色参考图（可选）</h3><p class="muted">导入的图片越多，生成的图片就越像。</p>
        <div class="pics wizard-pictures">${references.map((name, i) =>
          `<figure><img id="wizardRef${i}" alt="${esc(name)}"><button type="button" class="ghost" data-remove-ref="${i}">去掉</button></figure>`).join('')}</div>
        ${button('选图片（可多选）', 'wizardPickRefs', false, references.length >= 6)}
        <input type="file" id="wizardRefInput" accept="image/png,image/jpeg" multiple hidden></section>
        ${warnings.length ? `<p>${esc(warnings.join('；'))}</p><label><input type="checkbox" id="wizardWorld" ${view.world_accepted ? 'checked' : ''}>已核对会随角色卡导入的资料</label>` : ''}`,
      next(), () => go('more'));
      const check = () => $('wizardNext').disabled = !$('wizardCardName').value.trim() || !$('wizardCardText').value.trim() ||
        !!warnings.length && !$('wizardWorld').checked;
      const edit = () => { cardEdit = {name: $('wizardCardName').value, text: $('wizardCardText').value}; check(); };
      $('wizardCardName').oninput = $('wizardCardText').oninput = edit;
      if ($('wizardWorld')) $('wizardWorld').onchange = e => { set({world_accepted: e.target.checked}); check(); };
      for (const el of $('wizardBody').querySelectorAll('[data-check]')) el.oninput = () => {
        const changed = [...(view.review_id === review.id ? view.checks : checks)];
        changed[Number(el.dataset.check)] = el.value;
        set({review_id: review.id, checks: changed});
      };
      references.forEach((_, i) => imagePreview('wizardRef' + i, i));
      for (const el of $('wizardBody').querySelectorAll('[data-remove-ref]')) {
        el.onclick = () => run(() => update('reference', {index: Number(el.dataset.removeRef), remove: true}), el);
      }
      const images = $('wizardRefInput');
      $('wizardPickRefs').onclick = () => images.click();
      images.onchange = () => run(() => addImages([...images.files]));
      check();
      bind('wizardNext', () => go('look'));
    },
    look() {
      const card = inputCard();
      const custom = stage.avatar_name;
      const references = stage.references || [];
      const name = view.look_name || card.name;
      screen(`<p>最后给 TA 定个头像和名字。不想换就直接点「确定」。</p>
        <div class="wizard-crew">${custom ? '<img id="wizardAvatar" alt="所选头像" data-i18n-alt>' : card.picture ?
          `<img src="data:image/png;base64,${esc(card.picture)}" alt="角色卡头像" data-i18n-alt>` : avatar(roster.companion, 40)}
          ${button('上传头像', 'wizardPickAvatar')}${button('恢复默认', 'wizardResetLook', false, !custom && !view.look_name)}
          <input type="file" id="wizardAvatarInput" accept="image/png,image/jpeg" hidden></div>
        ${references.length ? `<p class="muted">也可以从参考图里选一张。</p><div class="pics wizard-pictures">${references.map((ref, i) =>
          `<button type="button" class="ghost" data-avatar-ref="${i}" aria-label="用 ${esc(ref)} 作头像"><img id="wizardAvatarRef${i}" alt=""></button>`).join('')}</div>` : ''}
        <label>名字 <input id="wizardLookName" maxlength="60" value="${esc(name)}"></label>`,
      next('确定'), stage.state === 'done' ? null : () => go('review'));
      if (custom) imagePreview('wizardAvatar', 'avatar');
      references.forEach((_, i) => imagePreview('wizardAvatarRef' + i, i));
      const nameInput = $('wizardLookName');
      nameInput.oninput = () => {
        set({look_name: nameInput.value === card.name ? '' : nameInput.value});
        $('wizardNext').disabled = !nameInput.value.trim();
        $('wizardResetLook').disabled = !custom && !view.look_name;
      };
      const file = $('wizardAvatarInput');
      $('wizardPickAvatar').onclick = () => file.click();
      file.onchange = () => run(() => addImages([...file.files], true));
      for (const el of $('wizardBody').querySelectorAll('[data-avatar-ref]')) {
        el.onclick = () => run(() => update('reference', {index: Number(el.dataset.avatarRef), avatar: true}), el);
      }
      bind('wizardResetLook', () => {
        set({look_name: ''});
        if (custom) return update('reference', {reset_avatar: true});
        paint();
      });
      bind('wizardNext', completeLife);
    },
    voice() {
      screen(`<div class="wizard-voice" id="wizardVoice">
          <div><label>音色 <select id="wizardVoiceKind" disabled>
            ${[['female', 7], ['male', 3]].flatMap(([sex, count]) => Array.from({length: count}, (_, i) =>
              `<option value="${sex}_${i + 1}">${sex === 'female' ? '女声' : '男声'} ${i + 1}</option>`)).join('')}
            <option value="clone">声音克隆</option>
          </select></label>
          <button type="button" class="ghost" id="wizardDefaultPreview" title="试听所选音色" aria-label="试听所选音色" disabled><span aria-hidden="true">🔊</span> <span>试听</span></button>
          <button type="button" class="ghost" id="wizardTuneToggle" title="调整所选音色" aria-expanded="false" aria-controls="wizardTuning" hidden>调音</button>
          <p class="muted">语音功能还在测试中，效果还不完美：偶尔会念错字，音色也未必和你想的一样。</p>
          ${tuningPanel('wizardTuning', '调整所选音色', '确认并选用这个音色',
            '这份调音对 TA 的所有音色都生效，换音色会沿用。确认后点「继续」，会用所选音色打开 TA 的语音回复。')}
          <div id="wizardCloneChoice" hidden>
            <p>选一条或多条清晰录音，合计 3–30 秒。</p>
            <label><input type="checkbox" id="wizardVoiceConsent"> 我已获得同意，可以使用这些录音</label>
          </div></div>
          <div id="wizardVoiceSources" hidden>
            <section aria-labelledby="wizardVoiceHeading">
              <h3 id="wizardVoiceHeading">导入的录音</h3><div class="wizard-voice-list"></div>
              <p class="muted" id="wizardNoVoiceSources" hidden>导入的记录里没有这位成员的可用录音。可以在下方上传音频来克隆。</p>
            </section>
            <div class="wizard-drop" id="wizardVoiceDrop">
              ${button('选择或拖入音频', 'wizardVoicePick')}
              <input type="file" id="wizardVoiceFile" accept=".mp3,.mp4,.wav,.m4a,.aac,.ogg,.webm" hidden>
              <p class="muted">支持 MP3、MP4、WAV、M4A 等格式，最多 24 MiB。</p>
              <p id="wizardVoiceFileName" data-i18n-skip hidden></p>
            </div>
          </div>
          <div id="wizardVoiceReady" hidden>
            <h3>克隆音色</h3>
            <button type="button" class="ghost" id="wizardVoicePreview" title="试听克隆音色" aria-label="试听克隆音色"><span aria-hidden="true">🔊</span> <span>试听</span></button>
          </div>
        </div>`, `${button('暂不设置音色', 'wizardVoiceSkip')}${next('继续', true)}`);
      const space = g.target, controls = $('wizardVoice'), kind = $('wizardVoiceKind'), confirm = $('wizardNext');
      const section = $('wizardVoiceSources'), list = section.querySelector('.wizard-voice-list');
      const consent = $('wizardVoiceConsent'), skip = $('wizardVoiceSkip'), status = $('guideError');
      const shown = () => isOpen() && page() === 'voice' && controls.isConnected;
      const request = (name, body = {}) => act('voice_clone_' + name, {space, ...body});
      const file = $('wizardVoiceFile'), fileName = $('wizardVoiceFileName'), drop = $('wizardVoiceDrop');
      const ready = $('wizardVoiceReady'), preview = $('wizardVoicePreview'), listen = $('wizardDefaultPreview');
      // listenTurn: a preset preview still on its way is dropped once the choice changes or the page is left.
      // chosen: Continue keeps the shared voice settings unless the user picked or tuned a voice here.
      // saving: Continue waits for the tuning confirm to land, so it never leaves with half the choice stored.
      let available, upload, resultState = 'idle', sample, voiceSample, listenTurn = 0, chosen = false, tuner = null, saving = false;
      const tuneToggle = $('wizardTuneToggle'), tuning = $('wizardTuning');
      const selected = () => [...list.querySelectorAll('input:checked')].map(el => el.value.split(':').map(Number));
      const stopListening = () => { listenTurn++; voiceSample?.pause(); tuner?.pause(); };
      const showTuning = open => {
        if (!open) tuner?.pause();
        tuning.hidden = !open;
        tuneToggle.setAttribute('aria-expanded', String(open));
      };
      function update() {
        const cloning = kind.value === 'clone';
        $('wizardCloneChoice').hidden = section.hidden = !cloning;
        controls.classList.toggle('wizard-voice-cloning', cloning);
        listen.hidden = cloning;
        // Tuning sits right after the preview, for whichever bundled voice is picked; a clone is tuned in settings.
        tuneToggle.hidden = cloning || !tuner;
        if (cloning) showTuning(false);
        listen.disabled = !available;
        stopListening();
        if (!cloning) list.querySelectorAll('audio').forEach(audio => audio.pause());
        confirm.textContent = cloning ? '确认克隆' : '继续';
        confirm.disabled = saving || cloning && (!available.installed || !available.recognition || !consent.checked || !(upload || selected().length));
        status.textContent = !cloning ? '' : !available.installed ? '这台电脑还没有安装本地 Qwen3-TTS，暂时无法克隆声音。'
          : !available.recognition ? '本机录音识别未安装。' : '';
      }
      function chooseFile(files) {
        if (!files.length) return;
        const picked = files[0];
        if (files.length !== 1 || !/\.(mp3|mp4|wav|m4a|aac|ogg|webm)$/i.test(picked.name)) {
          status.textContent = '请一次选择一份支持的音频或视频文件。';
          return;
        }
        if (picked.size > available.max_upload_bytes || !picked.size) {
          status.textContent = '请选择 24 MiB 以内的音频或视频。';
          return;
        }
        upload = picked;
        fileName.textContent = picked.name;
        fileName.hidden = false;
        list.querySelectorAll('input:checked').forEach(el => { el.checked = false; });
        update();
      }
      function showResult(state) {
        resultState = state;
        kind.parentElement.hidden = listen.hidden = tuneToggle.hidden = $('wizardCloneChoice').hidden = section.hidden = true;
        showTuning(false);
        stopListening();
        controls.classList.remove('wizard-voice-cloning');
        list.querySelectorAll('audio').forEach(audio => audio.pause());
        ready.hidden = state === 'done';
        skip.hidden = state === 'done';
        confirm.textContent = state === 'ready' ? '使用克隆音色' : '继续';
        confirm.disabled = false;
        status.textContent = '';
      }
      async function waitForClone(result) {
        controls.inert = confirm.disabled = skip.disabled = true;
        status.textContent = '正在本机克隆声音…';
        try {
          while (shown() && result.state === 'running') {
            await new Promise(resolve => setTimeout(resolve, 400));
            result = await request('status');
          }
          if (!shown()) return;
          if (result.state === 'ready' || result.state === 'done') showResult(result.state);
          else throw new Error(result.error || '声音克隆没能完成，请重试。');
        } finally {
          controls.inert = skip.disabled = false;
          if (shown() && resultState === 'idle') update();
        }
      }
      $('wizardVoicePick').onclick = () => file.click();
      file.onchange = () => { chooseFile(file.files); file.value = ''; };
      drop.ondragover = e => {
        e.preventDefault();
        if (e.dataTransfer.types.includes('Files')) {
          e.dataTransfer.dropEffect = 'copy';
          drop.classList.add('over');
        }
      };
      drop.ondragleave = e => { if (!drop.contains(e.relatedTarget)) drop.classList.remove('over'); };
      drop.ondrop = e => {
        e.preventDefault();
        drop.classList.remove('over');
        chooseFile(e.dataTransfer.files);
      };
      bind('wizardVoicePreview', async () => {
        if (sample && !sample.paused) { sample.pause(); return; }
        confirm.disabled = skip.disabled = true;
        try {
          if (!sample) {
            const {audio} = await request('preview');
            if (!shown()) return;
            sample = new Audio('data:audio/wav;base64,' + audio);
            box.addEventListener('close', () => sample.pause(), {once: true});
            sample.onplay = sample.onpause = sample.onended = () => {
              const playing = !sample.paused && !sample.ended;
              preview.lastElementChild.textContent = playing ? '暂停' : '试听';
              preview.title = playing ? '暂停语音' : '试听克隆音色';
              preview.setAttribute('aria-label', preview.title);
            };
          }
          await sample.play().catch(() => { throw new Error('试听音频暂时无法播放，请重试。'); });
        } finally {
          confirm.disabled = skip.disabled = false;
        }
      });
      bind('wizardDefaultPreview', async () => {
        if (voiceSample && !voiceSample.paused) { voiceSample.pause(); return; }
        tuner?.pause();
        const turn = ++listenTurn;
        const {audio} = await request('sample', {selection: kind.value});
        if (!shown() || turn !== listenTurn) return;
        const clip = voiceSample = new Audio('data:audio/wav;base64,' + audio);
        box.addEventListener('close', () => clip.pause(), {once: true});
        clip.onplay = clip.onpause = clip.onended = () => {
          const playing = clip === voiceSample && !clip.paused && !clip.ended;
          listen.lastElementChild.textContent = playing ? '暂停' : '试听';
          listen.title = playing ? '暂停语音' : '试听所选音色';
          listen.setAttribute('aria-label', listen.title);
        };
        await clip.play().catch(() => { throw new Error('试听音频暂时无法播放，请重试。'); });
      });
      $('wizardVoiceSkip').onclick = () => run(async () => {
        sample?.pause();
        stopListening();
        if (resultState === 'ready') await request('discard');
        await go('done');
      }, skip);
      confirm.onclick = () => run(async () => {
        confirm.disabled = true;
        stopListening();
        // This Continue has already read the choice; a tuning confirm landing now would store only half of it.
        tuner?.lock(true);
        try {
          if (resultState === 'ready') {
            sample?.pause();
            await request('use');
          }
          if (resultState === 'idle' && kind.value !== 'clone' && available && chosen) {
            await request('default', {selection: kind.value});
          }
          if (resultState !== 'idle' || kind.value !== 'clone') return await go('done');
          controls.inert = true;
          const input = upload ? {file: await readOriginalFile(upload).catch(() => {
            throw new Error('读不到这份音频文件，请重新选择。');
          })} : {sources: selected()};
          await waitForClone(await request('start', {consent: consent.checked, ...input}));
        } finally {
          controls.inert = false;
          tuner?.lock(false);
          if (shown() && resultState === 'idle' && available) update();
          else if (shown()) confirm.disabled = false;
        }
      });
      request('options').then(result => {
        if (!shown()) return;
        if (result.state === 'ready' || result.state === 'done') {
          showResult(result.state);
          return;
        }
        available = result;
        kind.disabled = false;
        kind.value = result.selection;
        list.innerHTML = result.sources.map(ref => `<div class="wizard-voice-source">
          <label><input type="checkbox" value="${ref.line}:${ref.index}"> <span data-i18n-skip>${esc(ref.label)}</span></label>
          <audio controls preload="none" aria-label="${esc(ref.label)}" src="${esc(ImportedTranscript.mediaUrl(space, ref.line, ref.index))}"></audio>
        </div>`).join('');
        for (const audio of list.querySelectorAll('audio')) {
          audio.onplay = () => list.querySelectorAll('audio').forEach(other => { if (other !== audio) other.pause(); });
        }
        $('wizardNoVoiceSources').hidden = !!result.sources.length;
        list.onchange = () => {
          if (selected().length) { upload = null; fileName.hidden = true; }
        };
        kind.addEventListener('change', () => { chosen = true; });
        tuner = VoiceUI.setupTuning(tuning, space, kind, {tuning: result.tuning, tuning_available: result.tuning_available, voices: {}});
        if (tuner) {
          tuneToggle.onclick = () => showTuning(tuning.hidden);
          tuning.querySelector('[data-tune="preview"]').addEventListener('click', () => { listenTurn++; voiceSample?.pause(); });
          tuning.addEventListener('tuningsaving', () => { saving = confirm.disabled = true; });
          tuning.addEventListener('tuningsaved', e => {
            saving = false;
            if (e.detail.ok) chosen = true;
            if (shown()) update();
          });
          box.addEventListener('close', () => tuner.pause(), {once: true});
        }
        controls.addEventListener('change', update);
        if (result.state === 'running' || result.state === 'error') kind.value = 'clone';
        update();
        if (result.state === 'running') run(() => waitForClone(result));
        if (result.state === 'error') status.textContent = result.error;
      }).catch(error => { if (shown()) { status.textContent = error.message; confirm.disabled = false; } });
    },
    crew() {
      const members = g.work_choices.filter(m => roster.work.includes(m.id));
      screen(`<p>最后看一眼每位成员的头像和名字。不想换就直接点「确定」，用默认的。</p>
        ${members.map(m => {
          if (!crew.has(m.id)) crew.set(m.id, {name: g.crew_names?.[m.id] ?? m.label});
          const own = crew.get(m.id);
          return `<div class="wizard-crew" data-crew="${esc(m.id)}">${own.preview ? `<img src="${esc(own.preview)}" alt="">` : avatar(m.id, 40)}
            <input type="text" maxlength="12" aria-label="${esc(m.label)} 的名字" value="${esc(own.name)}">
            <button type="button" class="ghost" data-up>上传头像</button><button type="button" class="ghost" data-reset>恢复默认</button>
            <input type="file" accept="image/png,image/jpeg" hidden></div>`;
        }).join('')}
        <p class="muted" id="wizardCrewBad" hidden>改过的名字至少两个字，且不能和别的成员重名，不然 @ 会分不清。</p>
        <p class="muted">这里改了全局都改：别的工作区、陪伴区和以前的聊天里，TA 都换成新名字和新头像。默认是每位成员现在的名字和头像，以后在设置里还能换。</p>`,
      next('确定'), g.route === 'skip' ? () => go('route') : !g.target ? () => go('pick') : null);
      const check = () => {
        const all = [...S.avatar_members, ...members.filter(m => !S.avatar_members.some(a => a.id === m.id))];
        const names = all.map(m => (roster.work.includes(m.id) ? crew.get(m.id)?.name ?? m.label : m.label).trim().toLowerCase());
        const bad = members.some(m => {
          const name = crew.get(m.id).name.trim().toLowerCase();
          return !name || (name !== m.label.toLowerCase() && (name.length < 2 || names.filter(other => other === name).length > 1));
        });
        $('wizardCrewBad').hidden = !bad;
        $('wizardNext').disabled = bad;
      };
      for (const row of $('wizardBody').querySelectorAll('[data-crew]')) {
        const own = crew.get(row.dataset.crew), m = members.find(item => item.id === row.dataset.crew);
        const name = row.querySelector('input[type="text"]'), file = row.querySelector('input[type="file"]');
        name.oninput = () => { own.name = name.value; check(); };
        row.querySelector('[data-up]').onclick = () => file.click();
        file.onchange = () => {
          if (!file.files.length) return;
          if (own.preview) URL.revokeObjectURL(own.preview);
          own.file = file.files[0]; own.preview = URL.createObjectURL(own.file); paint();
        };
        row.querySelector('[data-reset]').onclick = () => {
          if (own.preview) URL.revokeObjectURL(own.preview);
          crew.set(m.id, {name: m.label}); paint();
        };
      }
      check();
      bind('wizardNext', async () => {
        if (g.pending_import) await saveWorkImport();
        else if (!g.target) {
          await creationAction('choose', roster, false);
          g = S.creation;
        }
        for (const m of members) {
          const own = crew.get(m.id), name = own.name.trim();
          if (name !== (own.savedName || m.label)) {
            await act('member_name', {member: m.id, name, space: S.space.id});
            own.savedName = name;
          }
          if (own.file) {
            await uploadMemberAvatar(m.id, own.file, S.space.id);
            own.file = null;
          }
        }
        await go('done');
      });
    },
    done() {
      if (life()) {
        const {name, companion, chat_count: count, media_capacity_notice: capacityNotice} = g.prepared || {};
        screen(`<div class="wizard-done"><strong>✓</strong><div>${avatar(companion, 40)}</div>
          <p>和 <span data-i18n-skip>${esc(name || S.space.name)}</span> 的陪伴区建好了</p>
          <p class="muted"><span>${count ? `带进来 ${count} 段聊天。` : '没有导入聊天。'}</span> <span>角色卡已启用。</span></p>
          ${capacityNotice ? `<p role="status" data-i18n-skip>${esc(capacityNotice)}</p>` : ''}</div>`, next('进入聊天'));
        bind('wizardNext', () => creationAction('finish'));
        return;
      }
      const members = g.work_choices.filter(m => roster.work.includes(m.id));
      const imported = workImport();
      const count = imported?.chat_count ?? imported?.saved ?? 0;
      screen(`<div class="wizard-done"><strong>✓</strong><p><span data-i18n-skip>${esc(S.space.name)}</span> 建好了</p>
        <p class="muted"><span>${count ? `带进来 ${count} 段聊天。` : '没有导入聊天。'}</span> <span>成员：</span></p>
        <div class="row">${members.map(m => `<span>${avatar(m.id, 24)} ${asWritten(m.label)}</span>`).join('')}</div></div>`,
        next('进入聊天'));
      bind('wizardNext', () => creationAction('finish'));
    },
  };
  return {open, close() {
    for (const own of crew.values()) if (own.preview) URL.revokeObjectURL(own.preview);
    box.classList.remove('space-wizard');
  }};
}
