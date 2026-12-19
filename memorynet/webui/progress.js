'use strict';
// One view of software records. No phase, outcome or permission is inferred from an AI's prose.
const ProgressUI = (() => {
  let space = '', data = {}, poll = 0, loading = null;
  let context = null, lastSeen = 0, lastUser = 0;
  const drafts = new Map(), expanded = new Set(), starting = new Map();
  const feeds = new Map(), runningOnSwitch = new Set();
  // Records keep five phases; a person reads four stages that fit any task (user 2026-11-12).
  const SHORT = {'了解情况': '分析', '动手改': '生成', '测试': '检查', '写汇报': '交付', '交审核': '交付'};
  const STAGES = ['派出去', '进行中', '审核中', '已停止', '做完了'];
  const DONE_SHOWN = 5, QUIET_AFTER = 600, PROGRESS_POLL_MS = 2000;
  const time = seconds => seconds < 60 ? `${Math.floor(Math.max(0, seconds))} 秒` : `${Math.floor(seconds / 60)} 分`;
  const detail = (key, title, body) => `<details data-detail="${esc(key)}"><summary>${title}</summary>${body}</details>`;
  const clock = (base, live) => `<span data-seconds="${base}" data-live="${live ? Date.now() : 0}">${time(base)}</span>`;
  // "Now" is today: older rows go to 历史.
  const today = () => new Date().setHours(0, 0, 0, 0) / 1000;
  const fresh = e => !e.ended || Math.max(e.started, e.ended) >= today();
  const decide = el => el.dataset.activityKind === 'call_stopped' && el.textContent.includes('交给用户等决定：');
  const closedKeys = () => { try { return JSON.parse(localStorage.getItem('leswi-closed-' + space) || '[]'); } catch (e) { return []; } };

  const liveWaiting = '[data-missing-handoff], [data-user-review], [data-stalled]';
  function reset(keepLive = false) {
    for (const id of ['progressCalls', 'progressRecords', 'progressReleaseRecords', 'progressDispatch', 'progressDone']) $(id).replaceChildren();
    for (const el of [...$('progressWaiting').children]) if (!keepLive || !el.matches(liveWaiting)) el.remove();
    document.querySelectorAll('.member-notices').forEach(el => el.replaceChildren());
    lastSeen = lastUser = 0;
  }
  let notesOpen = true, workOpen = true, isLife = false;
  const saved = (key, fallback) => { try { const v = localStorage.getItem(key); return v === null ? fallback : v === '1'; } catch (_) { return fallback; } };
  const store = (key, value) => { try { localStorage.setItem(key, value ? '1' : '0'); } catch (_) {} };
  function syncSections() {
    const work = workOpen && !isLife;
    const panel = $('progressPanel');
    panel.hidden = !notesOpen && !work;
    panel.classList.toggle('collapsed', panel.hidden);
    panel.classList.toggle('notes-only', notesOpen && !work);
    panel.classList.toggle('work-only', work && !notesOpen);
    $('notepad').hidden = !notesOpen;
    $('progressScroll').hidden = !work;
    panel.querySelector('.progress-head').hidden = !work;
    $('notepadBtn').setAttribute('aria-expanded', String(notesOpen));
    $('workProgressBtn').hidden = isLife;
    $('workProgressBtn').setAttribute('aria-expanded', String(work));
  }
  function toggleSection(which, on) {
    if (which === 'notes') { notesOpen = on; store('leswi-notepad-open', on); }
    else { workOpen = on; store('leswi-progress-' + space, !on); }
    syncSections(); counts();
    if (which === 'work' && on) showUpdates($('progressScroll'));
  }
  function setState(state) {
    if (space !== state.space.id) {
      // The panel may be hidden or a running task may not have its first update yet.
      runningOnSwitch.clear();
      if (space) {
        for (const e of state.progress?.executions || []) if (!e.ended) runningOnSwitch.add(e.id);
      }
      space = state.space.id;
      loading = null; reset(); expanded.clear(); starting.clear(); feeds.clear();
      $('progressDetails').open = false;
    }
    isLife = !!state.life;
    notesOpen = saved('leswi-notepad-open', true);
    workOpen = !saved('leswi-progress-' + space, false);
    // Life chats do not have work records, but the user's own notepad still belongs to her.
    syncSections();
    data = state.progress || {}; render();
    if (!poll) {
      $('progressToggle').onclick = () => {
        const open = $('progressPanel').classList.contains('collapsed');
        notesOpen = workOpen = open;
        store('leswi-notepad-open', open); store('leswi-progress-' + space, !open);
        syncSections(); counts();
        if (open) showUpdates($('progressScroll'));
      };
      $('notepadBtn').onclick = () => toggleSection('notes', !notesOpen);
      $('workProgressBtn').onclick = () => toggleSection('work', !workOpen);
      $('closeNotepad').onclick = () => { toggleSection('notes', false); $('notepadBtn').focus(); };
      $('closeProgress').onclick = () => { toggleSection('work', false); $('workProgressBtn').focus(); };
      $('progressBody').addEventListener('toggle', e => {
        renderTaskReply(e.target);
        if (e.target.open) showUpdates(e.target);
      }, true);
      poll = setInterval(fetchProgress, PROGRESS_POLL_MS); setInterval(tick, 1000);
    }
    syncSections(); counts();
  }
  function fetchProgress(refresh = false) {
    if (!S || S.life) return;
    if (loading) return refresh === true ? loading.then(() => fetchProgress()) : loading;
    const requested = space;
    const request = act('progress', { space: requested }).then(result => {
      if (loading === request) { data = result; render(); }
    }).catch(e => {
      if (loading === request) $('progressCounts').textContent = '进度暂时没有更新：' + e.message;
    }).finally(() => { if (loading === request) loading = null; });
    return loading = request;
  }
  function taskStarting(d) {
    if (!S || S.life || !d.execution) return;
    const now = Date.now() / 1000;
    starting.set(d.execution, {member: d.member, label: label(d.member), lane: d.lane, starting: true,
      execution: {id: d.execution, title: d.task, started: now, updated: now}});
    render();
  }
  function taskStarted(execution) {
    const m = starting.get(execution);
    if (m) { m.execution.pulse = {kind: 'model'}; render(); }
  }
  function taskFreed(d) {
    if (d.execution) {
      if (starting.delete(d.execution)) render();
    } else {
      const pending = [...starting.values()].filter(m => m.member === d.member);
      for (const m of pending) starting.delete(m.execution.id);
      if (pending.length) render();
    }
  }
  // A certain hang the software cut (gpt_tools.tool_loop): said once, plainly, on the member's card.
  // Every stall is cut and she goes on (user 2026-11-13: the round never stops by itself).
  const stallText = s => s['第几次'] > 1 ? `已卡住 ${s['第几次']} 次，自动重试中` : '刚才卡住，已自动重试';
  function stalledLine(e) {
    const s = (e.metadata || {}).stalled;
    if (!s) return '';
    return `<p class="progress-said">${esc(`${stallText(s)}（最近：${s['步骤']} ${s['分钟']} 分钟）`)}</p>`;
  }
  // The same, short, after a name on the relay line: one part of that line.
  function stallNote(e) {
    const s = e && (e.metadata || {}).stalled;
    return !s ? [] : [`${label(e.member)} ${e.ended ? `这一轮卡住过 ${s['第几次']} 次` : stallText(s)}`];
  }
  // Words people wrote (a task, a reason, what she said) inside a line of the window's own words.
  const theirs = s => `<span data-i18n-skip>${esc(s)}</span>`;
  // An activity line in the pieces the software made it from (progress.clause): the window's verb, then the names it
  // touched kept as written, or the window's own word when there is none. Never cut from the joined text: a file name
  // or a search word may hold "；正在读：" itself.
  const doingText = parts => (parts || []).map(p => `<span>${esc(p.say)}</span>`
    + (p.names ? theirs(p.names.join('、')) : p.none ? `<span>${esc(p.none)}</span>` : '')
    + (p.more ? ` <span>${esc(`等 ${p.more} 个`)}</span>` : '')).join('<span>；</span>');
  // Several lines the window joins with ；: each its own piece, so a name inside one cannot swallow the next.
  const pieces = list => list.map(p => `<span>${esc(p)}</span>`).join('<span>；</span>');
  // Stalled twice or more and still going: one reminder per round in 等你处理, the user decides whether to stop it.
  const stalledAgain = e => { const s = (e.metadata || {}).stalled; return s && s['第几次'] > 1 && !e.ended && fresh(e); };
  // A card leaves 等你处理 once it is answered: its buttons are gone or used, or the user spoke after it.
  function settle() {
    for (const el of [...$('progressWaiting').children]) {
      const open = el.querySelector('button:not(:disabled),select:not(:disabled)');
      if (el.dataset.closed || (el.dataset.decide ? Number(el.dataset.after) < lastUser : !open)) $('progressDone').prepend(el);
    }
    for (const el of [...$('progressDone').children]) {
      if (!el.dataset.closed && !el.dataset.decide && el.querySelector('button:not(:disabled),select:not(:disabled)')) $('progressWaiting').appendChild(el);
    }
    const box = $('progressRelease');
    // Queued for a quiet source there is no bar yet; the card stays so a click is not seen to vanish (user 2026-11-17).
    box.hidden = !box.querySelector('button:not(:disabled)') && !box.querySelector('.upgrade-progress:not([hidden])') && !box.dataset.busy;
  }
  function counts() {
    settle();
    const busy = new Set(activeMembers().map(m => m.member)).size;
    const waiting = $('progressWaiting').children.length
      + (data.inbox || []).filter(r => r.status === '待确认' || r.status === '已送达待保存').length
      + $('progressRelease').querySelectorAll('button:not(:disabled)').length
      + $('progressIssues').children.length;
    $('progressCounts').textContent = busy || waiting ? `${busy} 人工作中 · ${waiting} 项等你处理` : '';
    $('progressCounts').hidden = !busy && !waiting;
    $('progressPanel').classList.toggle('quiet', !busy && !waiting && $('progressSending').hidden);
    $('progressTodayBox').hidden = !$('progressTasks').children.length;
    $('progressDetails').hidden = !$('progressRelay').querySelector('.progress-chain, .progress-card')
      && $('progressTodayBox').hidden && !$('progressOldTasks').querySelector('.progress-task')
      && !$('progressRelayDone').querySelector('.progress-chain')
      && !['progressDone', 'progressRecords', 'progressReleaseRecords', 'progressDispatch', 'progressCalls', 'progressIdle'].some(id => $(id).querySelector('.msg'));
    // Nothing for the user: the section goes away instead of saying so (second-version layout, user 2026-11-17).
    $('progressWaitBox').hidden = !waiting && !$('progressInbox').children.length && $('progressRelease').hidden;
    // The line above the input: who is working even with the panel folded away.
    const bar = $('workingBar'), ask = bar.querySelector('.waiting');
    bar.hidden = !S || !!S.life || !(busy || waiting);
    if (ask) { ask.hidden = !waiting; ask.textContent = `${waiting} 项等你处理`; }
    const collapsed = $('progressPanel').classList.contains('collapsed');
    $('progressToggle').textContent = collapsed ? '展开整个右栏' : '收起整个右栏';
    $('progressToggle').title = $('progressToggle').textContent;
    $('progressToggle').setAttribute('aria-expanded', String(!collapsed));
    $('workProgressCounts').textContent = $('progressCounts').textContent;
    $('workProgressCounts').hidden = $('progressCounts').hidden;
    $('workProgressBtn').title = $('progressCounts').textContent || '展开或收起进度详情';
  }
  // Every message placed in the thread passes here, also one that replaces its sending placeholder.
  function seen(el) {
    if (!el.dataset || !el.dataset.messageId) return;
    const id = Number(el.dataset.messageId);
    lastSeen = Math.max(lastSeen, id);
    if (el.classList.contains('user')) { lastUser = Math.max(lastUser, id); settle(); }
  }
  function closeNotice(el, host, title, key) {
    if (closedKeys().includes(key)) { el.dataset.closed = '1'; return; }
    const button = document.createElement('button'); button.className = 'ghost'; button.textContent = title;
    button.onclick = () => {
      el.dataset.closed = '1'; button.remove();
      localStorage.setItem('leswi-closed-' + space, JSON.stringify([...closedKeys(), key].slice(-200)));
      counts();
    };
    host.appendChild(button);
    return button;
  }
  function route(el) {
    seen(el);
    if (!S || S.life || !el.classList.contains('note') || el.dataset.backgroundDraw) return false;
    const needs = el.querySelector('button,select');
    const kind = context ? context.kind : '';
    if (kind === 'call_started') return false;
    el.dataset.activityKind = context ? context.kind : 'notice';
    // Where the notice sits in the chat: after the last message shown (kept notices replay at that same place).
    if (!needs) el.dataset.after = String(lastSeen);
    if (!needs && decide(el)) {
      // 知道了 (user 2026-11-14): a hand-back to the user may be only a report; she closes it, and it stays closed
      // after a refresh (the same words at the same place in the chat).
      el.dataset.decide = '1';
      closeNotice(el, el, '知道了', el.textContent + '@' + el.dataset.after);
    }
    if (el.dataset.held && needs?.matches('[data-yes]')) {
      closeNotice(el, needs.parentElement, '关闭', `held:${el.dataset.held}`)?.setAttribute('data-close-held', '');
    }
    const target = needs || el.dataset.decide ? 'progressWaiting' : kind.startsWith('release_') ? 'progressReleaseRecords'
      : ['call', 'call_stopped'].includes(kind) ? 'progressCalls' : kind === 'user' || el.classList.contains('route') ? 'progressDispatch' : 'progressRecords';
    if (context && context.member) el.dataset.member = context.member;
    const member = context && context.member;
    if (member && !needs && target === 'progressRecords') el.dataset.destination = 'member';
    const host = el.dataset.destination === 'member' ? [...document.querySelectorAll('.member-notices')].find(n => n.dataset.member === member) || $(target) : $(target);
    // Kept notices replay on refresh; the same line at the same place has only one destination. The same words
    // later in the chat are a new notice.
    if (!needs && [...document.querySelectorAll('#progressBody .msg')].some(n => n.textContent === el.textContent && n.dataset.after === el.dataset.after)) return true;
    host.appendChild(el);
    while (host.children.length > MAX_SHOWN) host.firstChild.remove();
    counts(); return true;
  }
  function timing(row) {
    if (!row) return '<div class="reply-time">用时：未记录</div>';
    const title = `本条用时 ${time(row.seconds)}` + (row.fetches ? ` · 翻了 ${row.fetches} 次记忆` : '')
      + (row.chapter ? ` · 工作记录 工${esc(row.chapter)}` : '');
    // each stage and each time is its own piece, so the English window can name them one by one
    const piece = (name, seconds) => `<span>${esc(name)}</span> <span>${time(seconds)}</span>`;
    return row.kind === 'chat' ? `<div class="reply-time">${title}</div>` : detail('reply-' + row.id, title,
      `<div class="reply-time">${row.segments.map(s => piece(SHORT[s.name] || s.name, s.seconds)).join(' · ')} · ${piece('排队', row.queue_seconds || 0)}</div>`);
  }
  // Why the task exists: the user's own words that started it (user 2026-11-14), never a summary.
  const why = e => e.why ? `<p class="progress-why">为什么：<span data-i18n-skip title="${esc(e.why)}">${esc(e.why)}</span></p>` : '';
  const notices = member => `<div class="member-notices" data-member="${esc(member)}"></div>`;
  const memberHead = (m, lane = m.lane) => `${avatar(m.member, 24)}<b data-i18n-skip>${esc(m.label)}</b>`
    + (lane == null ? '' : `<small class="progress-lane">${lane ? asWritten(laneTitle(lane)) : '主栏'}</small>`);
  function nextLegs(e) {
    const ref = e?.metadata?.relay_review || e?.metadata?.relay;
    const run = ref && data.relay?.runs?.[ref[0]], step = run?.steps[ref[1]];
    if (!step || run.halted) return [];
    if (e.kind !== 'review' && step.review === '待验收' && step.reviewer)
      return [`下一棒：${label(step.reviewer)} 验收`];
    return run.steps.filter(next => next.status === '等待' && next.needs?.includes(step.id))
      .map(next => `下一棒：${label(next.member)} 接手`);
  }
  function segments(e) {
    if (!e) return '';
    // Every execution keeps the same four stages; only recorded stage data can fill them.
    const stages = e.segments?.length ? e.segments : ['分析', '生成', '检查', '交付'].map(name => ({name, state: '未发生'}));
    return `<div class="progress-segments">${stages.map(s => `<div class="${s.state === '完成' ? 'done' : s.state === '进行中' ? 'active' : s.state === '上一轮' ? 'earlier' : ''}" title="${esc(s.name + (s.state === '上一轮' ? '（上一轮做过）' : ''))}"><i></i><small>${esc(SHORT[s.name] || s.name)}</small></div>`).join('')}</div>`;
  }
  const toolStage = e => e.tool_wait ? (e.tool_wait.kind === '后台任务' ? '等后台' : '等工具') : e.tool_error ? '工具报错' : '';
  const updateSlot = e => e.update_id ? `<div data-updates="${esc(e.id)}" data-version="${esc(e.update_id)}"${e.ended ? ' data-ended' : ''}></div>` : '';
  function rememberPosition(feed) {
    const list = feed.list;
    if (feed.box.open && list.clientHeight) {
      feed.top = list.scrollTop;
      feed.follow = list.scrollHeight - list.clientHeight - list.scrollTop < 8;
    }
  }
  function restorePosition(feed) {
    if (feed.box.open) feed.list.scrollTop = feed.follow ? feed.list.scrollHeight : feed.top;
  }
  function appendUpdates(feed, rows, path) {
    const list = feed.list;
    rememberPosition(feed);
    for (const row of rows) {
      if (row.id <= feed.last) continue;
      feed.last = row.id;
      const stamp = new Date(row.at).toTimeString().slice(0, 5);
      if (row.image) {
        if (!list.lastElementChild?.classList.contains('pics')) list.insertAdjacentHTML('beforeend', '<div class="pics"></div>');
        const tile = document.createElement('button');
        tile.type = 'button'; tile.title = '放大图片';
        const img = document.createElement('img');
        img.loading = 'lazy'; img.alt = '截图';
        img.src = spacePath(path + '/' + row.id + '?t=' + encodeURIComponent(TOKEN), space);
        tile.onclick = () => Viewer.open(img);
        tile.append(img); list.lastElementChild.append(tile);
      } else {
        list.insertAdjacentHTML('beforeend', `<p data-i18n-skip><time>${stamp}</time>${inline(esc(row.text))}</p>`);
      }
    }
    feed.box.hidden = !list.childElementCount;
    restorePosition(feed);
  }
  function showUpdates(root) {
    for (const slot of root.querySelectorAll('[data-updates]')) {
      if (slot.closest('details:not([open])') || isLife) continue;
      const {updates: id, version} = slot.dataset, ended = slot.hasAttribute('data-ended');
      let feed = feeds.get(id);
      if (!workOpen && !feed) continue;
      if (!feed || feed.ended !== ended) {
        const box = document.createElement('details');
        box.className = 'progress-updates'; box.open = !ended && !runningOnSwitch.has(id); box.hidden = true;
        box.innerHTML = '<summary>工作过程</summary><div class="progress-entries" tabindex="0"></div>';
        feed = {box, list: box.lastElementChild, ended, top: 0, follow: !ended, last: 0};
        // Native toggle is deferred. A poll between opening and that event would save the temporary top.
        box.firstElementChild.onclick = event => {
          event.preventDefault();
          rememberPosition(feed);
          box.open = !box.open;
          restorePosition(feed);
        };
        feeds.set(id, feed);
      }
      if (feed.box.parentNode !== slot) {
        slot.append(feed.box);
        restorePosition(feed);
      }
      if (!workOpen || feed.version === version) continue;
      feed.version = version;
      const path = '/api/progress/' + encodeURIComponent(id);
      api(spacePath(path + '?after=' + feed.last, space)).then(rows => {
        if (feeds.get(id) === feed && feed.version === version) appendUpdates(feed, rows, path);
      }).catch(() => {
        if (feeds.get(id) === feed && feed.version === version) feed.version = null;
      });
    }
  }
  function card(m) {
    const e = m.execution, key = e?.id || m.member, open = expanded.has(key);
    const next = nextLegs(e);
    const head = memberHead(m);
    const location = m.lane ? asWritten(laneTitle(m.lane)) : '主栏';
    const controls = !e ? '' : `<div class="progress-meta"><div class="progress-metrics">
      <small class="progress-time">${clock(e.seconds || 0, !e.ended)}</small>
      <small class="progress-location" title="${esc(m.lane ? laneTitle(m.lane) : '主栏')}"${m.lane ? ' data-i18n-skip-title' : ''}>${location}</small></div>
      <div class="progress-actions"><button data-interject="${esc(e.id)}" data-member="${esc(m.member)}" aria-expanded="false">插话</button>${stopControls(e)}</div></div>`;
    const relayRef = e?.metadata?.relay_review || e?.metadata?.relay;
    const relayRun = relayRef && data.relay?.runs?.[relayRef[0]];
    const leg = relayRun ? `第 ${relayRef[1] + 1}/${relayRun.steps.length} 棒` : '';
    const summary = (title, stage) => `<header><button class="progress-expand" aria-expanded="${open}" title="展开或收起进度详情">${head}<span class="progress-title" title="${esc(title)}" data-i18n-skip>${esc(title)}</span><small class="progress-step">${esc(stage)}</small>${leg ? `<small class="progress-leg">${esc(leg)}</small>` : ''}</button></header>`;
    // Keep the empty stage row from dispatch onward so receiving a chat record never changes card height.
    if (m.starting) return `<article class="progress-card${open ? ' open' : ''}" data-card="${esc(m.member)}" data-execution="${esc(e.id)}">
      ${summary(e.title || '', e.pulse ? '思考' : '准备')}${segments(e)}${controls}
      <div class="progress-more"><p class="progress-doing"><span class="pulse"></span>${e.pulse ? '正在思考…' : '正在准备…'}</p></div></article>`;
    if (!e) return `<article class="progress-card${open ? ' open' : ''}" data-card="${esc(m.member)}">${summary('等待实际活动', '准备')}
      <div class="progress-more">${notices(m.member)}</div></article>`;
    const waits = (m.waits || []).map(w => w.reason === '发布' ? '排队中：等待发布结束' : `排队中：等 ${label(w.holder)} 改完 ${(w.files || []).join('、') || '项目文件'}`);
    // think: a trace of thinking in the record; model: waiting for her next step. Both read 正在思考.
    // Waiting in the file queue is not thinking (Claude's review 11-12): the queue line says what she waits for.
    const live = !e.ended, waking = !waits.length && e.waking;
    const waitingOnTool = !waits.length && live && e.tool_wait;
    const backgroundOnly = waitingOnTool?.kind === '后台任务';
    const tasks = waitingOnTool && e.background_tasks?.length ? e.background_tasks : backgroundOnly ? [waitingOnTool] : [];
    const background = tasks.map(task => `<p class="progress-doing progress-background"><span>后台</span>${theirs(task.label)}${clock(task.seconds, live)}</p>`).join('');
    const toolError = !waits.length && live && e.tool_error;
    const think = !waitingOnTool && !toolError && !waits.length && e.pulse && ['think', 'model'].includes(e.pulse.kind);
    // Doing, thinking or talking shows that she is alive; only with none of the three is "no new activity" shown.
    const showCurrent = e.update_id || waitingOnTool || toolError;
    const doing = waking ? '<p class="progress-doing">电脑已唤醒，等待任务响应</p>'
      : waitingOnTool ? (backgroundOnly
          ? background
          : `<p class="progress-doing" title="${esc(waitingOnTool.label)}" data-i18n-skip-title><span class="pulse"></span>${waitingOnTool.label === e.activity ? doingText(e.activity_parts) : theirs(waitingOnTool.label)}</p>
             <small><span>工具已运行</span> ${clock(waitingOnTool.seconds, live)}</small>${background}`)
      : toolError ? `<p class="progress-doing">工具报错：${theirs(toolError.label)} · <span>等了</span> ${clock(toolError.seconds, false)} · ${theirs(toolError.detail)}</p>`
      : think ? `<p class="progress-doing"><span class="pulse"></span>正在思考… ${clock(e.pulse.seconds, live)}</p>`
      : !waits.length && e.pulse?.kind === 'talk' ? '<p class="progress-doing"><span class="pulse"></span>正在写回复</p>'
      : `<p class="progress-doing" title="${esc(e.activity)}" data-i18n-skip-title><span class="pulse"></span>${doingText(e.activity_parts)}</p>`;
    // Ten minutes with no next step: still shown as thinking, and also as quiet, so a hang can be seen (the longest
    // real gap was Codex's 641 s during a full suite).
    const long = think && e.pulse.kind === 'model' && e.pulse.seconds >= QUIET_AFTER;
    const quiet = e.pulse && !waits.length && !long ? '' : ` · ${clock(e.inactive_seconds, live)}<span>没有新活动</span>`;
    const files = e.observed_files.length;
    return `<article class="progress-card${open ? ' open' : ''}" data-card="${esc(m.member)}" data-execution="${esc(e.id)}">
      ${summary(e.title, waits.length ? '排队' : waking ? '等待响应' : toolStage(e) || (think ? '思考' : SHORT[e.phase] || '准备'))}${segments(e)}${controls}
      ${updateSlot(e)}${showCurrent ? `<div class="progress-current">${doing}</div>` : ''}
      <div class="progress-more">
      ${why(e)}${showCurrent ? '' : doing}${waitingOnTool && toolError ? `<p>最近报错：${theirs(toolError.label)} · ${theirs(toolError.detail)}</p>` : ''}${e.said && !e.update_id ? `<p class="progress-said">她说：<span data-i18n-skip title="${esc(e.said)}">${esc(e.said)}</span></p>` : ''}
      ${stalledLine(e)}
      <small>${e.round > 1 ? `<span>第 ${e.round} 轮</span> · ` : ''}<span>这一步已用</span> ${clock(e.phase_seconds, live)}${quiet}${files ? ` · <span>改了 ${files} 个文件</span>` : ''}</small>
      ${next.length ? `<small>${pieces(next)}</small>` : ''}${waits.length ? `<p>${pieces(waits)}</p>` : ''}
      <p class="progress-full" data-i18n-skip>${esc(e.task)}</p>
        ${files ? `<p>改了 ${files} 个文件：${esc(e.observed_files.map(f => /^[A-Za-z]:[\\/]/.test(f) ? f.split(/[\\/]/).pop() : f).join('、'))}</p>` : ''}
        ${m.has_claim ? `<small><span>认领文件：</span>${(m.claimed_files || []).length ? theirs(m.claimed_files.join('、')) : '<span>整个项目</span>'}</small>` : ''}
        <div class="progress-log">${e.activities.filter((a, i, all) => !i || JSON.stringify(a.parts) !== JSON.stringify(all[i - 1].parts)).slice(-12).reverse().map(a => `<p><span>${esc(SHORT[a.phase] || '其他')}</span>${doingText(a.parts)}</p>`).join('')}</div>
        ${notices(m.member)}</div></article>`;
  }
  function chain(executions) {
    const queued = (data.queued_handoffs || []).map(c => `<div class="progress-card"><p>${asWritten(label(c.from))} → 等 ${c.candidates.map(m => asWritten(label(m))).join(' 或 ')} 空出来（第 ${c.position} 位）</p><p>${theirs(c.task)}</p>${c.tier ? `<p>${esc(c.tier)}：${theirs(c.reason)}</p>` : ''}
      <button data-call-take="${esc(c.id)}">优先接办</button><button data-call-handled="${esc(c.id)}">已处理</button><button data-call-cancel="${esc(c.id)}">不用了</button></div>`).join('');
    const runs = Object.entries((data.relay || {}).runs || {});
    const name = s => label(s.member || s['成员'] || '');
    const live = runs.filter(([, r]) => r.steps.some(s => ['等待', '进行中'].includes(s.status) || s.review === '待验收' && !r.halted));
    // status: the parts of the line under the names, each its own piece
    const line = (names, states, status) => `<p class="progress-chain">${names.map((n, i) => `<span class="${states[i]}" data-i18n-skip>${esc(n)}</span>`).join('<em>→</em>')}</p><small>${status.map(p => `<span>${esc(p)}</span>`).join(' · ')}</small>`;
    const stepState = s => ['进行中'].includes(s.status) ? 'active' : s.status === '完成' ? 'done' : '';
    const runLine = ([rid, r]) => {
      const at = r.steps.findIndex(s => ['进行中', '等待', '停止', '待核实'].includes(s.status) || s.review === '待验收' && !r.halted);
      const leg = executions.filter(e => e.metadata.relay?.[0] === rid && e.metadata.relay?.[1] === at)
        .sort((a, b) => b.started - a.started)[0];
      const hand = executions.find(e => leg && e.parent === leg.id && e.kind === 'review' && !e.ended) || leg;
      return line(r.steps.map(name), r.steps.map(stepState),
        [...(at < 0 ? ['已结束'] : [`第 ${at + 1}/${r.steps.length} 棒`, r.steps[at].status === '完成' ? r.steps[at].review : r.steps[at].status]), ...stallNote(hand), ...(r.halted ? ['已停下：' + (r.reason || '原因未记录')] : [])]);
    };
    // A chain shows while it runs; once it ends it leaves for 历史 (user 2026-11-12). Returns [now, ended].
    const ended = [];
    if (live.length) return [queued + live.map(run => live.length === 1 || run[1].scoped_lane === undefined ? runLine(run)
      : `<div><small>${run[1].scoped_lane ? asWritten(laneTitle(run[1].scoped_lane)) : '主栏'}</small>${runLine(run)}</div>`).join(''), ended];
    // The handover chain still running: follow who called whom.
    const byId = new Map(executions.map(e => [e.id, e]));
    const latest = executions.filter(e => e.metadata.called_by && fresh(e)).sort((a, b) => !b.ended - !a.ended || b.started - a.started)[0];
    if (latest) {
      let root = latest;
      while (root.metadata.called_by && byId.has(root.parent)) root = byId.get(root.parent);
      const steps = [root];
      for (let cur = root, next; (next = executions.filter(e => e.parent === cur.id && e.metadata.called_by).sort((a, b) => a.started - b.started)[0]); cur = next) steps.push(next);
      const running = steps.findIndex(e => !e.ended), last = steps[steps.length - 1];
      const shown = line(steps.map(e => label(e.member)), steps.map(e => !e.ended ? 'active' : e.status === '完成' ? 'done' : ''),
        [...(running >= 0 ? [`第 ${running + 1}/${steps.length} 棒`, `${label(steps[running].member)} 在做`] : ['已结束' + (last.metadata.halt_reason ? '：' + last.metadata.halt_reason : '')]),
          ...stallNote(steps[running >= 0 ? running : steps.length - 1])]);
      if (running >= 0) return [queued + shown, ended];
      ended.push(shown);
    }
    if (runs.length) ended.push(runLine(runs[runs.length - 1]));
    return [queued || '<small>现在没有接力</small>', ended];
  }
  function resumed(e) {
    if (e.metadata.resumed_execution) return true;
    const [run, step] = e.metadata.relay || [];
    return !!data.relay?.runs?.[run]?.steps[step]?.resumed_to;
  }
  function task(e) {
    const busy = (data.members || []).some(m => m.member === e.member && m.busy);
    const stopped = e.task_status === '已停止';
    const reason = e.metadata.error ? '未能回答：' + e.metadata.error : e.metadata.assignment_reason || '失败原因未记录';
    const failure = stopped && e.status === '失败' ? `<p class="error progress-failure">${esc(reason)}</p>` : '';
    const resume = !stopped ? '' : resumed(e) ? '<small>已经接着做了</small>' : e.metadata.safety_blocked ? `<button data-dismiss="${esc(e.id)}">不用了</button>`
      : !busy && ['已停止', '失败', '中断待核实'].includes(e.status) ? `<div class="row"><button data-resume="${esc(e.id)}">接着做</button><button data-dismiss="${esc(e.id)}">不用了</button><small>${e.project ? '接着做：重新开一轮，带上已做的改动' : '接着做：在原对话继续这条请求'}</small></div>` : '';
    return `<div class="progress-task">${detail('task-' + e.id, `${avatar(e.member, 18)}${theirs(e.title)}<small>${stopped ? esc(e.status) : clock(e.seconds, !e.ended)}</small>`, result(e))}${failure}${resume}</div>`;
  }
  function activeMembers() {
    const busy = [...(data.members || []).filter(m => m.busy), ...(data.parallel || [])];
    for (const m of busy) if (m.execution) starting.delete(m.execution.id);
    for (const e of data.executions || []) if (e.ended) starting.delete(e.id);
    const pending = [...starting.values()];
    return [...busy.filter(m => m.execution || !pending.some(p => p.member === m.member)), ...pending];
  }
  function renderLaneWorkers() {
    const busy = activeMembers();
    for (const slot of $('spaces').querySelectorAll('.lane-workers')) {
      const workers = busy.filter(m => m.lane === slot.dataset.lane && m.execution && !m.execution.ended && !m.waits?.length);
      const key = JSON.stringify(workers.map(m => m.member));
      if (slot.dataset.workers === key) continue;
      slot.dataset.workers = key;
      slot.innerHTML = workers.map(m => `<span class="av-dot" role="img" title="${esc(m.label)} · 正在做事" aria-label="${esc(m.label)} · 正在做事">${avatar(m.member, 17)}<i class="state-dot work"></i></span>`).join('');
    }
  }
  function stopControls(e) {
    const id = esc(e.id), stopping = e.status === '正在停止';
    const undo = e.stop_deadline ? `<button data-stop-undo="${id}">撤销停止</button>` : '';
    return undo + `<button data-stop="${id}" data-deadline="${e.stop_deadline || ''}" ${stopping ? 'disabled' : ''}>${stopping ? '正在停止' : '停止'}</button>`;
  }
  function render() {
    const focused = document.activeElement, focusCard = focused?.closest('#progressMembers [data-card]');
    const feedFocus = focused?.closest('.progress-updates');
    for (const feed of feeds.values()) rememberPosition(feed);
    const focusKey = focusCard && (focusCard.dataset.execution || focusCard.dataset.card);
    const focusAction = ['.progress-expand', '[data-stop]', '[data-stop-undo]', '[data-interject]'].find(selector => focused?.matches(selector));
    renderLaneWorkers();
    const opened = new Set([...$('progressBody').querySelectorAll('details[open][data-detail]')].map(d => d.dataset.detail));
    const memberNotes = [...$('progressBody').querySelectorAll('.msg[data-destination="member"]')];
    const executions = data.executions || [];
    const members = data.members || [];
    const activeAt = m => m.execution ? m.execution.updated : 0;
    const busy = activeMembers().sort((a, b) => activeAt(b) - activeAt(a));
    // Only the compact bar follows activity. Keep parallel cards together, newest start first.
    const cards = [...busy].sort((a, b) => a.label.localeCompare(b.label, 'en', {sensitivity: 'base'})
      || a.member.localeCompare(b.member) || (b.execution?.started || 0) - (a.execution?.started || 0)
      || (a.execution?.id || '').localeCompare(b.execution?.id || ''));
    const idle = members.filter(m => !busy.some(active => active.member === m.member));
    const queued = members.flatMap(m => (m.next || []).filter(n => n.lane != null).map(n =>
      `<details class="progress-card progress-queued" data-detail="queue-${esc(m.member)}-${esc(n.assignment || n.user_id)}" data-queued-lane="${esc(n.lane)}">
        <summary>${memberHead(m, n.lane)}<span class="progress-title" title="${esc(n.task)}" data-i18n-skip>${esc(n.task)}</span>
          <small class="progress-queue-status">${n.after?.length ? '等待前置任务' : '排队中'}</small>${n.assignment ? '' :
          `<button data-member="${esc(m.member)}" data-queue-cancel="${esc(n.user_id)}">取消</button>`}</summary>
        <p>${theirs(n.task)}</p>${n.after?.length ? `<small>等这些前置任务：${asWritten(n.after.map((member, i) =>
          label(member) + (n.prerequisites?.[i] ? ' · ' + n.prerequisites[i] : '')).join('、'))}</small>`
          : n.reason ? `<small>${esc(n.reason)}</small>` : ''}</details>`)).join('');
    const list = $('progressMembers'), markup = cards.map(card).join('') + queued;
    const activeDrafts = [...drafts.values()].filter(d => d.space === space && !isLife);
    if (!activeDrafts.length) list.innerHTML = markup;
    else {
      const previous = [...list.children];
      list.insertAdjacentHTML('beforeend', markup);
      const buttons = new Map([...list.querySelectorAll('[data-interject]')].map(b => [b.dataset.interject, b]));
      for (const draft of activeDrafts) {
        const button = buttons.get(draft.execution);
        placeDraft(draft, previous.includes(button?.closest('[data-card]')) ? null : button);
      }
      for (const el of previous) if (!activeDrafts.some(d => d.box === el)) el.remove();
      if (focused?.closest('.interjection') && focused.isConnected && focused !== document.activeElement) focused.focus({preventScroll: true});
    }
    $('workingBar').innerHTML = busy.slice(0, 3).map(m => {
      // 翻记忆 is its own word on the bar (user 2026-11-14), from the software's own activity line, not her prose.
      const e = m.execution || {}, stage = (m.waits || []).length ? '排队' : e.waking ? '等待响应' :
        toolStage(e) || (/正在翻记[忆录]/.test(e.activity || '') ? '翻记忆' : e.pulse && ['think', 'model'].includes(e.pulse.kind) ? '思考' : SHORT[e.phase] || '准备');
      return `<button data-goto="${esc(m.member)}" data-jump-execution="${esc(e.id || '')}" title="${esc([e.title, (e.tool_wait || e.tool_error)?.label].filter(Boolean).join(' · '))}" data-i18n-skip-title><span class="pulse"></span>${avatar(m.member, 18)}${asWritten(m.label)} · <span>${esc(stage)}</span> · ${clock(
        stage === '等后台' || stage === '等工具' ? e.tool_wait.seconds : e.seconds || 0, !e.ended)}</button>`;
    }).join('') + (busy.length > 3 ? `<button data-goto="">+${busy.length - 3}</button>` : '') + '<button class="waiting" data-goto="wait" hidden></button>';
    $('workingBar').querySelectorAll('[data-goto]').forEach(b => b.onclick = () => goto(b.dataset.goto, b.dataset.jumpExecution));
    // Idle people already appear on the left. Keep only their notices, under the folded records.
    $('progressIdle').innerHTML = idle.map(m => notices(m.member)).join('');
    for (const note of memberNotes) {
      const host = [...document.querySelectorAll('.member-notices')].find(n => n.dataset.member === note.dataset.member);
      (host || $('progressRecords')).appendChild(note);
    }
    // 已送达: she has it, taken in before her next step (2026-11-13); the card stays until that execution ends.
    $('progressInbox').innerHTML = (data.inbox || []).map(r => `<div class="progress-card progress-ask"><b>插话给 ${esc(label(r.member))} · ${esc(r.status === '已送达' ? '已送到' : r.status)}</b><p>${theirs(r.text)}</p>`
      + (r.files?.length ? `<small data-i18n-skip>${esc(r.files.map(f => f.name).join('、'))}</small>` : '')
      + (r.status === '待确认' ? `<small><span>插话未确认送达</span>${r.execution_status ? ' · <span>原任务状态：</span><span>' + esc(r.execution_status) + '</span>' : ''}</small><div class="row"><button data-inbox="${esc(r.id)}">重新送出</button><button data-delete="${esc(r.id)}">删除</button></div>`
        : r.status === '已送达待保存' ? `<small>已送到，保存失败。重试保存不会再次发送。</small><button data-save-inbox="${esc(r.id)}">重试保存</button>`
        : r.status === '已送达' ? '<small>成员已确认接收</small>' : r.offered ? '<small>已交给命令行，尚未确认接收</small>'
          : r.tool_wait ? `<small><span>${r.tool_wait.kind === '后台任务' ? '等后台任务：' : '等工具：'}</span>${theirs(r.tool_wait.label)}，插话尚未送达</small>`
          : '<small>插话尚未送达，等成员能接收时再送</small>') + '</div>').join('');
    const options = authors => members.filter(m => !(authors || []).includes(m.member) && (S.members || []).some(s => s.id === m.member && s.enabled))
      .map(m => `<option value="${esc(m.member)}" data-i18n-skip>${esc(m.label)}</option>`).join('');
    $('progressWaiting').querySelectorAll('[data-missing-handoff], [data-user-review]').forEach(n => n.remove());
    for (const [rid, run] of Object.entries((data.relay || {}).runs || {})) {
      if (run.halted) continue;
      run.steps.forEach((step, index) => {
        if (step.reviewer !== '用户' || step.status !== '完成' || step.review !== '待验收') return;
        const node = document.createElement('div'); node.className = 'progress-card'; node.dataset.userReview = rid;
        node.innerHTML = `<b>待你验收</b><p>${theirs(step.what)}</p><p>${theirs(step.output?.['交付'] || '')}</p>
          <button data-verdict="pass">验收通过</button><button class="ghost" data-verdict="return">退回修改</button>`;
        for (const button of node.querySelectorAll('[data-verdict]'))
          button.onclick = () => action('progress_user_review', {relay: rid, index, accepted: button.dataset.verdict === 'pass'});
        $('progressWaiting').appendChild(node);
      });
    }
    for (const c of data.missing_handoffs || []) {
      const node = document.createElement('div'); node.className = 'progress-card'; node.dataset.missingHandoff = c.id;
      // 不用交 (user 2026-11-14): a plain chat or a finished report needs no next member; the card must be closable.
      node.innerHTML = `<b>${esc(c.text)}</b><p>${theirs(c.task)}</p><select aria-label="接手成员"><option value="">任何空着的成员</option>${options(c.authors)}</select><button data-handoff="${esc(c.id)}">交给她</button><button class="ghost" data-handoff-dismiss="${esc(c.id)}">不用交</button>`;
      $('progressWaiting').appendChild(node);
    }
    document.querySelectorAll('#progressWaiting [data-stalled], #progressDone [data-stalled]').forEach(n => n.remove());
    // Rebuilt from the record on every refresh: a new stall updates the count on the same reminder.
    for (const e of executions.filter(stalledAgain)) {
      const s = e.metadata.stalled, node = document.createElement('div');
      node.className = 'progress-card'; node.dataset.stalled = e.id;
      node.innerHTML = `<b>${esc(label(e.member))} 这一轮已卡住 ${esc(String(s['第几次']))} 次</b><p>最近卡在：${esc(s['步骤'])}，卡了 ${esc(String(s['分钟']))} 分钟</p>`
        + `<p>每次都已自动中断卡住的那一步，她在接着做。</p><p>${theirs(e.task)}</p>`
        + `<div class="row">${stopControls(e)}<small>要不要停下这一轮，由你决定</small></div>`;
      $('progressWaiting').appendChild(node);
    }
    const [relayNow, relayEnded] = chain(executions);
    $('progressRelay').innerHTML = relayNow;
    $('progressRelayBox').hidden = !$('progressRelay').querySelector('.progress-chain, .progress-card');
    $('progressRelayDone').innerHTML = relayEnded.join('');
    // Now: today's tasks not set aside; of those done, only the latest few, the rest wait in 历史.
    const kept = e => fresh(e) && !e.metadata.dismissed && !resumed(e);
    // A failed reply and its resume action are never buried by the simplified layout.
    const issues = executions.filter(e => kept(e) && e.task_status === '已停止' && e.status === '失败');
    $('progressIssues').innerHTML = issues.map(task).join('');
    const now = executions.filter(e => kept(e) && !issues.includes(e)), done = now.filter(e => e.task_status === '做完了');
    const more = done.slice(DONE_SHOWN), old = [...more, ...executions.filter(e => !kept(e))];
    const dispatched = members.flatMap(m => (m.next || []).filter(n => n.lane == null).map(n => `<p>${avatar(m.member, 18)} ${asWritten(m.label)} · ${theirs(n.task)}</p>`)).join('');
    $('progressTasks').innerHTML = STAGES.map(stage => {
      const rows = (stage === '派出去' ? dispatched : '') + (stage === '做完了' ? done.slice(0, DONE_SHOWN) : now.filter(e => e.task_status === stage)).map(task).join('')
        + (stage === '做完了' && more.length ? `<small>还有 ${more.length} 条 · 在历史里</small>` : '');
      return rows ? `<h4>${stage}</h4>${rows}` : '';
    }).join('');
    $('progressOldTasks').innerHTML = old.slice(0, 40).map(task).join('') || '<small>没有更早的任务</small>';
    $('progressBody').querySelectorAll('details[data-detail]').forEach(d => {
      d.open = opened.has(d.dataset.detail);
      if (d.open) renderTaskReply(d);
    });
    showUpdates($('progressBody'));
    for (const [id, feed] of feeds) if (!feed.box.isConnected) feeds.delete(id);
    if (feedFocus && focused.isConnected) focused.focus({preventScroll: true});
    $('progressBody').querySelectorAll('[data-stop]').forEach(b => b.onclick = () => action('progress_stop', {execution: b.dataset.stop}));
    $('progressBody').querySelectorAll('[data-stop-undo]').forEach(b => b.onclick = () => action('progress_stop', {execution: b.dataset.stopUndo, undo: true}));
    $('progressMembers').querySelectorAll('[data-queue-cancel]').forEach(b => b.onclick = event => {
      event.preventDefault();
      return action('progress_queue_cancel', {member: b.dataset.member, user_id: Number(b.dataset.queueCancel)});
    });
    $('progressBody').querySelectorAll('[data-resume]').forEach(b => b.onclick = () => action('progress_resume', {execution: b.dataset.resume}));
    $('progressBody').querySelectorAll('[data-dismiss]').forEach(b => b.onclick = () => action('progress_dismiss', {execution: b.dataset.dismiss}));
    $('progressBody').querySelectorAll('[data-call-take]').forEach(b => b.onclick = () => action('progress_call_take', {id: b.dataset.callTake}));
    $('progressBody').querySelectorAll('[data-call-handled]').forEach(b => b.onclick = () => action('progress_call_cancel', {id: b.dataset.callHandled, handled: true}));
    $('progressBody').querySelectorAll('[data-call-cancel]').forEach(b => b.onclick = () => action('progress_call_cancel', {id: b.dataset.callCancel}));
    $('progressBody').querySelectorAll('[data-handoff]').forEach(b => b.onclick = () => action('progress_handoff', {execution: b.dataset.handoff, member: b.parentElement.querySelector('select').value}));
    $('progressBody').querySelectorAll('[data-handoff-dismiss]').forEach(b => b.onclick = () => action('progress_handoff_dismiss', {execution: b.dataset.handoffDismiss}));
    $('progressBody').querySelectorAll('[data-interject]').forEach(b => b.onclick = () => {
      openDraft(b);
    });
    // A real button also supports Enter and Space. Stopping never toggles the details.
    $('progressMembers').querySelectorAll('[data-card]').forEach(c => {
      const button = c.querySelector('.progress-expand');
      button.onclick = () => {
        const m = c.dataset.execution || c.dataset.card;
        expanded.has(m) ? expanded.delete(m) : expanded.add(m);
        c.classList.toggle('open', expanded.has(m)); button.setAttribute('aria-expanded', String(expanded.has(m)));
      };
    });
    $('progressInbox').querySelectorAll('[data-inbox],[data-delete]').forEach(b => b.onclick = () => action('progress_inbox', {id: b.dataset.inbox || b.dataset.delete, delete: !!b.dataset.delete}));
    $('progressInbox').querySelectorAll('[data-save-inbox]').forEach(b => b.onclick = () => action('progress_inbox', {id: b.dataset.saveInbox, save_only: true}));
    for (const e of executions) if (e.reply_id) document.querySelectorAll(`[data-message-id="${e.reply_id}"] .reply-timing`).forEach(el => {
      if (!el.querySelector('details[open]')) el.innerHTML = timing({...e, queue_seconds: e.metadata.queue_seconds, fetches: Number(el.dataset.fetches) || 0});
    });
    counts(); tick();
    if (focusKey && focusAction) {
      const card = [...$('progressMembers').querySelectorAll('[data-card]')].find(c => (c.dataset.execution || c.dataset.card) === focusKey);
      card?.querySelector(focusAction)?.focus({preventScroll: true});
    }
  }
  // From the line above the input to the panel: unfold it and bring that member's card (or 等你处理) into view.
  function goto(member, execution) {
    if (!workOpen) toggleSection('work', true);
    const target = execution ? $('progressMembers').querySelector(`[data-execution="${CSS.escape(execution)}"]`) : member === 'wait' ? $('progressWaitBox') : member ? $('progressMembers').querySelector(`[data-card="${CSS.escape(member)}"]`) : $('progressMembers');
    if (!target) return;
    const card = target.closest('[data-card]');
    if (card && !card.classList.contains('open')) card.querySelector('.progress-expand').click();
    target.scrollIntoView({block: 'nearest'});
    target.classList.add('flash'); setTimeout(() => target.classList.remove('flash'), 1200);
  }
  function renderTaskReply(node) {
    const key = node.dataset?.detail;
    if (!node.open || !key?.startsWith('result-') || node.childElementCount > 1) return;
    const execution = (data.executions || []).find(e => e.id === key.slice(7));
    if (execution?.metadata.reply) node.insertAdjacentHTML('beforeend', `<div class="md">${md(execution.metadata.reply)}</div>`);
  }
  function testResult(t) {
    if (!t.done) return '尚未记录结束';
    if (t.background_state === 'completed') return '后台任务已完成';
    if (t.background_state === 'failed') return '后台任务失败';
    if (['stopped', 'killed'].includes(t.background_state)) return '后台任务已停止';
    return t.exit_code == null ? '退出结果未记录' : '退出码 ' + t.exit_code;
  }
  function result(e) {
    const c = e.metadata.changes;
    return `${why(e)}<p class="progress-full" data-i18n-skip>${esc(e.task)}</p><table><tr><th>文件变化</th><td>${c ? Object.entries(c).filter(([,v]) => Array.isArray(v) && v.length).map(([k,v]) => `${esc(({added:'新增',modified:'修改',deleted:'删除'})[k] || k)}：${esc(v.join('、'))}`).join('<br>') || '没有文件变化' : '未记录'}</td></tr>
      <tr><th>测试结果</th><td>${e.tests.map(t => `<code>${esc(t.command)}</code><br>${t.before_latest_edit ? '<span>再次修改前运行</span> · ' : ''}<span>${esc(testResult(t))}</span>`).join('<hr>') || '未记录'}</td></tr>
      ${e.metadata.review_tier ? `<tr><th>审核安排</th><td>${esc(e.metadata.review_tier)}：${theirs(e.metadata.review_reason)}</td></tr>` : ''}
      <tr><th>尚未验证</th><td>${e.unverified.map(esc).join('<br>')}</td></tr></table>`
      + (e.metadata.stop_notice ? `<p>${esc(e.metadata.stop_notice)}</p>` : '')
      + (e.ended ? updateSlot(e) : '')
      + (e.metadata.reply ? detail('result-' + e.id, '最终回复', '') : '')
      + detail('dispatch-' + e.id, '派发详情', `<p>${e.metadata.called_by ? (e.metadata.returned ? '交回结果的成员：' : '交给她的成员：') + asWritten(label(e.metadata.called_by)) : '<span>用户安排</span>'}${e.metadata.call_hop && !e.metadata.returned ? ' · <span>第 ' + e.metadata.call_hop + ' 跳</span>' : ''}</p>`);
  }
  function statistics(stats) {
    if (!stats) return '';
    const line = s => `聊天：${s.chat.n} 条${s.chat.seconds === null ? '，用时未记录' : '，平均 ' + time(s.chat.seconds)}；干活（动手、审核）：${s.work.n} 次${s.work.seconds === null ? '，用时未记录' : '，平均 ' + time(s.work.seconds)}<br>失败 ${s.failed} · 停止 ${s.stopped} · 待核实 ${s.unconfirmed}`;
    return '<h3>分类用时</h3><p class="muted">只用能够关联的执行记录；旧记录沿用已登记的类别。失败和停止单列，不计入成功平均值。</p>'
      + `<p>${line(stats.total)}</p>` + stats.members.map(m => `<p><b data-i18n-skip>${esc(label(m.member))}</b><br>${line(m)}</p>`).join('');
  }
  async function action(name, body) {
    const requested = space;
    try { await act(name, { ...body, space: requested }); if (space === requested) await fetchProgress(true); }
    catch (e) { if (space === requested) toast(e.message); }
  }
  function tick() {
    // The server measures awake time; don't extrapolate an old sample across a suspended window.
    document.querySelectorAll('#progressPanel [data-seconds], #workingBar [data-seconds]').forEach(el => {
      const since = Number(el.dataset.live);
      el.textContent = time(+el.dataset.seconds + (since ? Math.min(PROGRESS_POLL_MS, Math.max(0, Date.now() - since)) / 1000 : 0));
    });
    document.querySelectorAll('#progressPanel [data-stop]').forEach(b => {
      if (b.dataset.deadline) b.textContent = `立即停止（${Math.max(0, Math.ceil(Number(b.dataset.deadline) - Date.now()/1000))}）`;
    }); counts();
  }
  // Each draft owns its DOM and uploads. Polling may replace the card, even while the user is typing.
  function placeDraft(draft, button) {
    const {box} = draft;
    const meta = button?.closest('.progress-meta'), host = meta?.parentElement || $('progressMembers');
    const before = meta ? meta.nextSibling : null;
    button?.setAttribute('aria-expanded', 'true');
    box.querySelector('small').textContent = meta ? '等她接收确认后会显示已送到' : '已结束，将单独发给这位成员';
    box.querySelector('b').hidden = !!meta;
    if (host.moveBefore && box.isConnected) host.moveBefore(box, before);
    else host.insertBefore(box, before);
  }
  function discardFiles(draft, files) {
    for (const file of files) if (file.preview) URL.revokeObjectURL(file.preview);
    if (files.length && !draft.sending) {
      act('progress_discard_uploads', {space: draft.space, interjection_draft: draft.owner,
        attachments: files.map(f => f.id)}).catch(e => toast(e.message));
    }
  }
  function closeDraft(draft) {
    if (drafts.get(draft.id) !== draft) return;
    drafts.delete(draft.id);
    draft.box.remove();
    discardFiles(draft, draft.files);
    const button = $('progressMembers').querySelector(`[data-interject="${CSS.escape(draft.execution)}"]`);
    button?.setAttribute('aria-expanded', 'false');
    return button;
  }
  function openDraft(button) {
    const {member, interject: execution} = button.dataset;
    const id = draftKey(space, execution), prior = drafts.get(id);
    if (prior) { prior.input.focus(); return; }
    const box = document.createElement('div');
    box.className = 'interjection';
    box.innerHTML = `<b hidden>插话给 ${esc(label(member))}</b>
      <textarea rows="2" spellcheck="false" aria-label="插话给 ${esc(label(member))}" placeholder="写下补充，或拖入图片和文件"></textarea>
      <div class="interjection-files"></div>
      <div class="interjection-actions"><input type="file" multiple hidden>
        <button data-interject-attach title="添加附件（也可以拖进来或粘贴）">附件</button>
        <button data-interject-cancel aria-label="取消插话">取消</button>
        <button data-interject-send title="发送（Enter）">发送</button></div><small></small>`;
    const input = box.querySelector('textarea'), picker = box.querySelector('input');
    const submit = box.querySelector('[data-interject-send]'), cancel = box.querySelector('[data-interject-cancel]');
    const attach = box.querySelector('[data-interject-attach]'), chips = box.querySelector('.interjection-files');
    const files = [], draft = {id, space, member, execution, box, input, files, owner: crypto.randomUUID()};
    drafts.set(id, draft);
    let uploading = 0;
    function sync() {
      input.readOnly = cancel.disabled = attach.disabled = !!draft.sending;
      submit.disabled = !!draft.sending || !!uploading || (!input.value.trim() && !files.length);
      chips.querySelectorAll('.attachment-remove').forEach(b => b.disabled = !!draft.sending);
    }
    draft.sync = sync;
    function showFiles() {
      renderChips(chips, files, i => {
        discardFiles(draft, files.splice(i, 1));
        showFiles();
      });
      sync();
    }
    async function addFiles(list, card, image) {
      if (draft.sending) return;
      uploading++; sync();
      try {
        if (card) list = [await FileCards.draggedFile(card)];
        else if (image) {
          const response = await fetch(image.src, {redirect: 'error'});
          if (!response.ok) throw Error('没能读取拖入的文件，请重试。');
          const blob = await response.blob();
          const name = /\.(png|jpe?g)$/i.test(image.alt) ? image.alt : (blob.type === 'image/jpeg' ? '图片.jpg' : '图片.png');
          list = [new File([blob], name, {type: blob.type})];
        }
        for (const file of list) {
          if (drafts.get(id) !== draft) break;
          await upload(file, draft.space, item => {
            if (drafts.get(id) === draft) { files.push(item); showFiles(); }
            else discardFiles(draft, [item]);
          }, draft.owner);
        }
      } catch (e) { toast('拖放失败：' + e.message); }
      finally {
        uploading--; sync();
        if (box.isConnected && draft.space === space) box.scrollIntoView({block: 'nearest'});
      }
    }
    attach.onclick = () => picker.click();
    picker.onchange = () => { addFiles([...picker.files]); picker.value = ''; };
    input.onpaste = e => {
      if (!e.clipboardData?.files.length) return;
      e.preventDefault();
      let n = files.filter(f => f.preview).length;
      addFiles([...e.clipboardData.files].map(f => f.type.startsWith('image/') && (!f.name || f.name === 'image.png')
        ? new File([f], pastedName(f, ++n), {type: f.type}) : f));
    };
    box.ondragover = e => { e.preventDefault(); box.classList.add('over'); };
    box.ondragleave = e => { if (!box.contains(e.relatedTarget)) box.classList.remove('over'); };
    box.ondrop = e => {
      box.classList.remove('over');
      const card = e.dataTransfer.getData(FileCards.dragType);
      // A picture dragged from this window can be a URL rather than a File. Never fetch arbitrary dropped URLs.
      const url = e.dataTransfer.getData('text/uri-list');
      const image = url && [...document.querySelectorAll('.pics img, .attachment-preview img, .note-pic img')]
        .find(img => img.src === url && new URL(img.src).origin === location.origin);
      if (card || image || e.dataTransfer.files.length) { e.preventDefault(); addFiles([...e.dataTransfer.files], card, image); }
    };
    input.oninput = sync;
    input.onkeydown = e => {
      if (e.isComposing) return;
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit.click(); }
      if (e.key === 'Escape') { e.preventDefault(); cancel.click(); }
    };
    cancel.onclick = () => closeDraft(draft)?.focus();
    submit.onclick = () => sendInterjection(draft);
    placeDraft(draft, button); sync();
    input.focus(); box.scrollIntoView({block: 'nearest'});
  }
  function interjectionResult(kind, event) {
    const draft = [...drafts.values()].find(d => d.sending && d.request_id === event.request_id);
    if (!draft) return;
    if (kind === 'failed' && !event.recorded) { draft.sending = false; draft.sync(); }
    else closeDraft(draft);
  }
  async function sendInterjection(draft) {
    const {space: origin, member, execution, input, files} = draft;
    const text = input.value.trim(), attachments = files.map(f => f.id);
    if (draft.sending || (!text && !attachments.length)) return;
    const key = JSON.stringify([text, attachments]);
    if (draft.key !== key) { draft.key = key; draft.request_id = crypto.randomUUID(); }
    draft.sending = true; draft.sync();
    const body = {space: origin, text, attachments, request_id: draft.request_id, interjection_draft: draft.owner};
    try {
      const result = await act('progress_interject', {...body, member, execution});
      if (result.status === '普通消息') {
        if (space !== origin) throw Error('空间已切换，请回原空间发送。');
        toast(result.notice);
        // Keep the draft until the user event confirms the ordinary message was recorded.
        await act('send', {...body, interjection: execution, member, send_window: sendWindow});
        return;
      }
      closeDraft(draft);
      if (space !== origin) toast('插话已登记，请回原空间查看是否送达。');
      else await fetchProgress(true);
    } catch (e) { draft.sending = false; draft.sync(); toast(e.message); }
  }
  function release() {
    if (!S || S.life || !upgrade) return;
    const box = $('progressRelease');
    box.innerHTML = '<h4>发布与升级</h4>';
    const button = $('upgradeBtn').cloneNode(true); button.removeAttribute('id'); button.onclick = doUpgrade; box.appendChild(button);
    if (!$('upgradeProgress').hidden) box.appendChild($('upgradeProgress').cloneNode(true));
    const branch = upgradeBranch(upgrade);
    box.dataset.busy = ['queued', 'preparing', 'upgrading'].includes(branch) ? '1' : '';
    if (branch === 'queued') {
      const note = document.createElement('small'); note.className = 'release-note';
      note.textContent = '等成员手上的改动停下、源码约一分半钟没再变，就开始复制和跑测试';
      box.appendChild(note);
    }
    box.querySelectorAll('[id]').forEach(el => el.removeAttribute('id'));
    $('upgradeBtn').hidden = true; $('upgradeProgress').hidden = true; counts();
  }
  return {setState, reset, route, seen, timing, fetchProgress, renderLaneWorkers, interjectionResult, release, statistics,
    taskStarting, taskStarted, taskFreed,
    context: value => {context = value;}};
})();
