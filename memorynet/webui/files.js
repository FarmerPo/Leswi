'use strict';
// Delivery cards and their reader never navigate to an internal file endpoint.
(() => {
  function sizeLabel(size) {
    if (!Number.isFinite(size)) return '大小待读取';
    if (size < 1024) return `${size} 字节`;
    if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
    return `${(size / (1024 * 1024)).toFixed(1)} MB`;
  }

  function fileURL(file, mode) {
    const url = new URL(file.url, location.href);
    if (url.origin !== location.origin || !url.pathname.startsWith('/api/file/')) throw new Error('文件地址不正确');
    if (mode) url.searchParams.set('preview', mode);
    return url.href;
  }
  const dragType = 'application/x-leswi-file';
  async function draggedFile(payload) {
    const source = JSON.parse(payload);
    if (typeof source.name !== 'string' || !source.name) throw new Error('文件地址不正确');
    const url = new URL(fileURL(source));
    if (!/^\/api\/file\/\d+\/\d+$/.test(url.pathname) || url.searchParams.get('download') !== '1'
        || !url.searchParams.has('file_key') || url.searchParams.has('t')) throw new Error('文件地址不正确');
    const response = await fetch(url, {redirect: 'error'});
    if (!response.ok) throw new Error('文件暂时无法读取');
    const content = await response.blob();
    return new File([content], source.name, {type: content.type.split(';')[0]});
  }
  const extension = file => (file.name.match(/\.([^.]+)$/)?.[1] || '').toLowerCase();
  const typeLabel = file => extension(file).toUpperCase() || '文件';
  const formats = new Map([
    ['docx', ['word', 'docx.svg']], ['doc', ['word', 'docx.svg']],
    ['xlsx', ['excel', 'xlsx.svg']], ['xls', ['excel', 'xlsx.svg']],
    ['pptx', ['slides', 'pptx.svg']], ['ppt', ['slides', 'pptx.svg']],
    ['pdf', ['pdf']], ['txt', ['text']],
    ['md', ['markdown', 'markdown.svg']], ['markdown', ['markdown', 'markdown.svg']],
    ['py', ['python', 'python.svg']], ['html', ['html', 'html5.svg']], ['htm', ['html', 'html5.svg']],
  ]);
  let reader = null, readerClose = null, historyTurn = 0, historyBefore = null;

  async function fileAction(file, error, button, action = 'save_file') {
    button.disabled = true;
    error.textContent = '';
    try {
      const space = new URL(fileURL(file)).searchParams.get('space');
      const result = await act(action, {original: file.original, index: file.index, ...(space !== null ? {space} : {})});
      return result.ok !== false; // The user may cancel the native destination picker.
    } catch (e) {
      const prefix = {save_file: '另存为失败：', copy_file: '复制失败：'};
      error.textContent = (prefix[action] || '打开失败：') + e.message;
      return false;
    }
    finally { button.disabled = false; }
  }

  // Scripts and SVG run (user's choice 2026-12-05) two frames deep, like a panel plugin: the window holds the panel
  // proxy served on another port (no token in its address, so none in the page's base URL), and the proxy holds the
  // page in an srcdoc frame with allow-scripts only. Its CSP blocks fetches and outside resources, and the proxy's
  // frame-src 'none' stops the page loading any outside address into its own frame (Edge checked 2026-12-05: no request
  // reached the address). WebRTC is not covered: it can still carry the file's own text out, and the notice says so.
  // The proxy reports the page being replaced, even before it finished loading, and the preview is closed then. A
  // blocked outside load may leave the page where it was (no leave, no close), so the notice keeps the two apart.
  const htmlPolicy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; media-src data:; "
    + "font-src data:; connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'; object-src 'none'";
  const htmlRisk = '网页里的脚本会运行。它读不到软件和你的其他数据，也打不开外部网址；网页一旦离开当前页面，预览就会关掉。但网页如果用 WebRTC 连出去，这个文件里的内容可能被带走。';
  async function htmlFrame(text, name, signal) {
    const fragment = document.createElement('template');
    fragment.innerHTML = text;
    for (const el of fragment.content.querySelectorAll('meta, base, link, iframe, frame, frameset, object, embed, form, portal')) el.remove();
    for (const el of fragment.content.querySelectorAll('*')) for (const attr of [...el.attributes]) {
      const key = attr.name.toLowerCase(), value = attr.value.trim();
      if ((key.includes(':') && !(key === 'xlink:href' && value.startsWith('#')))
          || /^(action|formaction|srcset|ping|poster|background|data|target|srcdoc)$/.test(key)
          || (key === 'href' && !value.startsWith('#'))
          || (key === 'src' && !(el.tagName === 'IMG' && /^data:image\/(?:png|jpeg|gif|webp);base64,/i.test(value)))) el.removeAttribute(attr.name);
    }
    const html = `<!doctype html><meta http-equiv="Content-Security-Policy" content="${htmlPolicy}"><meta charset="utf-8">`
      + fragment.innerHTML;
    const {origin} = await act('preview_sandbox');
    if (new URL(origin).origin !== origin || origin === location.origin) throw new Error('预览暂时无法打开');
    const frame = document.createElement('iframe'); frame.title = name; frame.referrerPolicy = 'no-referrer';
    frame.setAttribute('sandbox', 'allow-scripts allow-same-origin');  // the proxy's own, on its own origin; the page gets less
    let sent = false;
    addEventListener('message', e => {
      if (e.source !== frame.contentWindow || e.origin !== origin || typeof e.data?.method !== 'string') return;
      if (e.data.method === 'ui/notifications/sandbox-proxy-ready' && !sent) {
        sent = true;
        frame.contentWindow.postMessage({jsonrpc: '2.0', method: 'ui/notifications/sandbox-resource-ready', params: {html}}, origin);
      } else if (e.data.method === 'ui/notifications/sandbox-left' && frame.isConnected) {
        const notice = document.createElement('p'); notice.className = 'file-document';
        notice.textContent = '这个网页想跳到别的地址，预览已关掉。要看完整效果，可以另存为后用浏览器打开。';
        frame.replaceWith(notice);
      }
    }, {signal});
    frame.src = origin + '/sandbox.html';
    return frame;
  }

  function sourceText(pre, text) {
    const tokens = /(?:\/\/[^\n]*|#[^\n]*|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|\b(?:def|class|function|const|let|var|return|import|from|if|else|for|while|new|async|await|true|false|None|null)\b|\b\d+(?:\.\d+)?\b)/g;
    let at = 0;
    for (const match of text.matchAll(tokens)) {
      const token = document.createElement('span');
      token.className = /^[#\/]/.test(match[0]) ? 'code-comment' : /^['"]/.test(match[0]) ? 'code-string' : 'code-token';
      token.textContent = match[0]; pre.append(text.slice(at, match.index), token);
      at = match.index + match[0].length;
    }
    pre.append(text.slice(at));
  }

  async function fileResponse(url, signal) {
    const response = await fetch(url, {cache: 'no-store', signal});
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || '文件暂时无法读取');
    return response;
  }

  function pdfPreview(file, content, error, signal) {
    const nav = document.createElement('div'); nav.className = 'file-pdf-nav';
    const buttons = ['上一页', '下一页'].map(label => {
      const button = document.createElement('button'); button.type = 'button'; button.className = 'ghost';
      button.textContent = label; return button;
    });
    const status = document.createElement('span'); status.setAttribute('aria-live', 'polite');
    const img = document.createElement('img'); img.alt = file.name;
    let page = 1, total = 0, url;
    nav.append(buttons[0], status, buttons[1]);
    content.replaceChildren(nav, img);
    const release = () => { if (url) URL.revokeObjectURL(url); };
    signal.addEventListener('abort', release, {once: true});
    const show = async number => {
      buttons.forEach(button => button.disabled = true); error.textContent = '';
      status.textContent = '正在读取文件…';
      try {
        const next = new URL(fileURL(file, 'pdf')); next.searchParams.set('page', number);
        const response = await fileResponse(next, signal), blob = await response.blob();
        if (signal.aborted) return;
        total = Number(response.headers.get('X-Leswi-PDF-Pages'));
        if (blob.type !== 'image/png' || !Number.isSafeInteger(total) || total < number) throw new Error('文件暂时无法读取');
        release(); url = URL.createObjectURL(blob); img.src = url; page = number;
      } catch (e) {
        if (!signal.aborted) error.textContent = '预览失败：' + e.message;
      } finally {
        status.textContent = total ? `${page} / ${total}` : '';
        buttons[0].disabled = page <= 1; buttons[1].disabled = page >= total;
      }
    };
    buttons[0].onclick = () => show(page - 1); buttons[1].onclick = () => show(page + 1);
    return show(page);
  }

  async function preview(file, trigger) {
    readerClose?.();
    const panel = document.createElement('div'); panel.id = 'filePreview';
    panel.classList.toggle('file-preview-web', file.preview === 'html');
    panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-modal', 'true'); panel.setAttribute('aria-labelledby', 'filePreviewName');
    panel.innerHTML = '<section class="file-preview-shell"><header class="file-preview-head">'
      + '<div class="file-preview-heading"><h2 id="filePreviewName" data-i18n-skip></h2><small data-file-meta></small></div>'
      + '<button type="button" class="ghost" data-save>另存为</button><button type="button" class="ghost" data-close aria-label="关闭预览">关闭</button></header>'
      + '<div class="file-preview-error" role="status"></div><div class="file-preview-content" tabindex="0">正在读取文件…</div></section>';
    reader = panel;
    const controller = new AbortController();
    panel.querySelector('h2').textContent = file.name;
    panel.querySelector('[data-file-meta]').textContent = typeLabel(file) + ' · ' + sizeLabel(file.size);
    const content = panel.querySelector('.file-preview-content'), error = panel.querySelector('.file-preview-error');
    const close = () => {
      controller.abort(); panel.remove(); removeEventListener('keydown', keys, true);
      if (reader === panel) { reader = null; readerClose = null; }
      if (trigger?.isConnected) trigger.focus({preventScroll: true});
    };
    const keys = e => {
      if (e.target instanceof Element && e.target.closest('#contextMenu')) return;
      if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); close(); }
      else if (e.key === 'Tab') {
        const focusable = [...panel.querySelectorAll('button:not(:disabled), [tabindex="0"], a[href], audio[controls]')].filter(el => el.checkVisibility());
        const first = focusable[0], last = focusable.at(-1);
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    };
    readerClose = close;
    panel.querySelector('[data-close]').onclick = close;
    panel.onclick = e => { if (e.target === panel) close(); };
    const save = panel.querySelector('[data-save]'); save.onclick = () => fileAction(file, error, save);
    document.body.append(panel); addEventListener('keydown', keys, true);
    panel.querySelector('[data-close]').focus();
    try {
      if (file.preview === 'image') {
        const img = document.createElement('img'); img.alt = file.name;
        img.onload = () => { if (reader === panel) content.replaceChildren(img); };
        img.onerror = () => { if (reader === panel) content.textContent = '图片暂时无法读取，请重试或保存文件。'; };
        img.src = fileURL(file);
      } else if (file.preview === 'pdf') {
        await pdfPreview(file, content, error, controller.signal);
      } else if (file.preview === 'audio') {
        const audio = player(file, 'file-preview-audio');
        audio.onerror = () => { if (reader === panel) error.textContent = '这段音频暂时放不了，可以另存为后用别的软件听。'; };
        content.replaceChildren(audio);
      } else if (!file.preview) {
        content.textContent = '这个格式暂不支持在软件里预览。你可以保存文件，再用对应的软件打开。';
      } else {
        const mode = file.preview;
        const response = await fileResponse(fileURL(file, mode === 'office' ? mode : 'text'), controller.signal);
        if (mode === 'office') {
          const data = await response.json();
          const {renderOffice} = await import('./vendor/office-preview.js');
          if (reader === panel) content.replaceChildren(renderOffice(data));
        } else {
          const text = await response.text();
          if (reader !== panel) return;
          if (mode === 'html') {
            const frame = await htmlFrame(text, file.name, controller.signal);
            if (reader !== panel) return;
            const risk = document.createElement('p'); risk.className = 'file-preview-risk'; risk.textContent = htmlRisk;
            content.before(risk); content.replaceChildren(frame);  // the notice is up before the page's scripts start
            return;
          }
          const article = document.createElement('article'); article.dataset.i18nSkip = '';
          if (/^(md|markdown)$/.test(extension(file))) { article.className = 'md file-document'; article.innerHTML = md(text); }
          else {
            const pre = document.createElement('pre'); article.append(pre);
            if (/^(txt|log|csv)?$/.test(extension(file))) { article.className = 'file-document file-plain'; pre.textContent = text; }
            else { article.className = 'file-source'; sourceText(pre, text); }
          }
          content.replaceChildren(article);
        }
      }
    } catch (e) {
      if (reader !== panel || e.name === 'AbortError') return;
      content.textContent = ''; error.textContent = '预览失败：' + e.message;
    }
  }

  function card(file) {
    fileURL(file); // Reject foreign URLs before creating any interactive controls.
    const el = document.createElement('section'); el.className = 'file-card';
    const error = document.createElement('div'); error.className = 'file-card-error'; error.setAttribute('role', 'status');
    const [format, logo] = file.image || file.preview === 'image' ? ['image']
      : (formats.get(extension(file)) || ['file']);
    const icon = document.createElement(logo ? 'img' : 'span'); icon.className = 'file-format-icon';
    icon.dataset.format = format; icon.dataset.i18nSkip = '';
    icon.setAttribute('aria-hidden', 'true');
    if (logo) {
      icon.src = '/file-icons/' + logo;
      icon.alt = '';
      icon.draggable = false; // Drag the attachment, not the logo.
    } else if (format === 'text' || format === 'pdf') {
      icon.textContent = typeLabel(file);
    }
    const name = document.createElement('span'); name.className = 'file-card-name'; name.textContent = file.name; name.dataset.i18nSkip = '';
    const size = document.createElement('span'); size.className = 'file-card-size'; size.textContent = '· ' + sizeLabel(file.size);
    const open = document.createElement('button'); open.type = 'button'; open.className = 'file-card-open';
    open.title = file.name; open.dataset.i18nSkipTitle = ''; open.setAttribute('aria-label', '打开 ' + file.name + ' · ' + sizeLabel(file.size));
    open.append(icon, name, size); open.onclick = () => preview(file, open);
    open.draggable = Boolean(file.download_url);
    const browserDrag = event => {
      if (!file.download_url) return;
      const download = fileURL({url: file.download_url});
      const filename = file.name.replace(/[:\r\n]/g, '_');
      event.dataTransfer.clearData();
      event.dataTransfer.setData('DownloadURL', 'application/octet-stream:' + filename + ':' + download);
      event.dataTransfer.setData(dragType, JSON.stringify({name: file.name, url: download}));
      event.dataTransfer.effectAllowed = 'copy';
    };
    open.ondragstart = browserDrag;
    const actions = document.createElement('div'); actions.className = 'file-card-actions';
    const kind = document.createElement('small'); kind.className = 'file-card-kind'; kind.textContent = typeLabel(file);
    const view = document.createElement('button'); view.type = 'button'; view.textContent = '打开'; view.onclick = () => preview(file, view);
    const more = document.createElement('button'); more.type = 'button'; more.textContent = '▾';
    more.setAttribute('aria-label', '更多文件操作'); more.setAttribute('aria-expanded', 'false');
    const menu = document.createElement('div'); menu.className = 'file-card-menu'; menu.hidden = true;
    const toggle = shown => { menu.hidden = !shown; more.setAttribute('aria-expanded', String(shown)); };
    more.onclick = () => toggle(menu.hidden);
    menu.onkeydown = e => { if (e.key === 'Escape') { toggle(false); more.focus(); e.stopPropagation(); } };
    const copy = document.createElement('button'); copy.type = 'button'; copy.className = 'file-card-copy'; copy.textContent = '复制文件';
    copy.onclick = async () => { if (await fileAction(file, error, copy, 'copy_file')) toast('已复制文件'); };
    for (const [label, action] of [['用默认软件打开', 'open_file'], ['在文件夹中显示', 'show_file'], ['另存为', 'save_file']]) {
      const button = document.createElement('button'); button.type = 'button'; button.textContent = label;
      if (action === 'open_file' && file.system_open === false) {
        button.disabled = true; button.title = '此格式可能运行代码，请另存为或在文件夹中查看。';
      }
      button.onclick = async () => { await fileAction(file, error, button, action); toggle(false); more.focus(); };
      menu.append(button);
    }
    actions.append(kind);
    if (S?.file_drag_grip && file.download_url) {
      const grip = document.createElement('button'); grip.type = 'button'; grip.className = 'file-card-grip';
      grip.textContent = '拖出'; grip.title = '按住拖到其他窗口';
      grip.draggable = true; grip.ondragstart = browserDrag;
      grip.onpointerenter = e => {
        if (!e.isTrusted || e.pointerType !== 'mouse' || e.buttons) return;
        const rect = grip.getBoundingClientRect(), scale = devicePixelRatio;
        const geometry = {dx: (e.clientX - rect.left) * scale, dy: (e.clientY - rect.top) * scale,
          width: rect.width * scale, height: rect.height * scale, at: Date.now()};
        const space = new URL(fileURL(file)).searchParams.get('space');
        act('prepare_file_drag', {original: file.original, index: file.index, space, geometry}).catch(() => {});
      };
      actions.append(grip);
    }
    actions.append(copy, view, more, menu); el.append(open);
    if (file.preview === 'audio') el.append(player(file, 'file-card-audio'));
    el.append(actions, error);
    return el;
  }

  function player(file, className) {
    const audio = document.createElement('audio'); audio.className = className;
    audio.controls = true; audio.preload = 'none';
    audio.setAttribute('aria-label', '播放语音');
    audio.src = fileURL(file);
    return audio;
  }

  function voicePlayer(file) {
    const wrap = document.createElement('div');
    wrap.className = 'voice-player';
    wrap.innerHTML = '<button type="button" class="icon-btn voice-play" aria-label="播放语音" title="播放语音">'
      + '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 5 11 7-11 7z"/><path d="M7 6h3v12H7zm7 0h3v12h-3z"/></svg></button>'
      + '<input type="range" min="0" max="0" step="any" value="0" aria-label="播放进度" disabled>'
      + '<span class="voice-time">语音</span>'
      + '<button type="button" class="icon-btn voice-options" title="播放选项" aria-label="播放选项" aria-expanded="false">⋯</button>'
      + '<small class="voice-error" role="status"></small>';
    const audio = player(file, 'voice-native');
    audio.hidden = true;
    wrap.append(audio);
    const play = wrap.querySelector('.voice-play'), seek = wrap.querySelector('input'),
      time = wrap.querySelector('.voice-time'), options = wrap.querySelector('.voice-options'),
      error = wrap.querySelector('.voice-error');
    const clock = seconds => {
      const whole = Math.floor(seconds);
      return Math.floor(whole / 60) + ':' + String(whole % 60).padStart(2, '0');
    };
    const updateTime = () => {
      if (!Number.isFinite(audio.duration) || !audio.duration) return;
      seek.disabled = false;
      seek.max = audio.duration;
      seek.value = audio.currentTime;
      seek.style.setProperty('--played', (100 * audio.currentTime / audio.duration) + '%');
      const duration = clock(Math.ceil(audio.duration));
      seek.setAttribute('aria-valuetext', clock(audio.currentTime) + ' / ' + duration);
      time.textContent = duration;
    };
    const updatePlay = () => {
      const playing = !audio.paused && !audio.ended;
      wrap.classList.toggle('is-playing', playing);
      play.title = playing ? '暂停语音' : '播放语音';
      play.setAttribute('aria-label', play.title);
    };
    const fail = () => { updatePlay(); error.textContent = '语音暂时无法播放。'; };
    audio.onloadedmetadata = audio.ontimeupdate = updateTime;
    audio.onplay = audio.onpause = audio.onended = updatePlay;
    audio.onerror = fail;
    play.onclick = () => {
      if (!audio.paused && !audio.ended) return audio.pause();
      error.textContent = '';
      if (audio.error) audio.load();
      audio.play().catch(e => { if (e.name !== 'AbortError') fail(); });
    };
    seek.oninput = () => { audio.currentTime = seek.valueAsNumber; updateTime(); };
    options.onclick = () => {
      audio.hidden = !audio.hidden;
      options.setAttribute('aria-expanded', String(!audio.hidden));
    };
    return wrap;
  }

  function mount(root, files, includeImages = false) {
    if (!files.length || root.querySelector('.file-cards')) return;
    // Pictures already show inline with their own buttons; a second card for them only repeats it.
    const ready = files.filter(file => file.preview === 'voice' ||
      ((includeImages || !file.image) && file.url && file.original != null && file.index != null));
    if (!ready.length) return;
    const cards = document.createElement('div'); cards.className = 'file-cards'; cards.setAttribute('aria-label', '附件');
    for (const file of ready) {
      try {
        if (file.preview !== 'voice') { cards.append(card(file)); continue; }
        const wrap = document.createElement('div');
        wrap.className = 'voice-message';
        if (file.url) wrap.append(voicePlayer(file));
        if (file.caption) {
          const words = document.createElement('p');
          words.textContent = file.caption;
          words.setAttribute('data-i18n-skip', '');
          wrap.append(words);
        }
        cards.append(wrap);
      } catch (_) { /* An invalid attachment never becomes a live control. */ }
    }
    if (!cards.childElementCount) return;
    for (const old of root.querySelectorAll('.files')) if (old.textContent.startsWith('附件：')) old.remove();
    const body = root.querySelector('.body') || (root.matches('.msg.user') ? root.firstElementChild : root);
    body.append(cards);
  }
  async function history(reset, space, lane, isCurrent) {
    const turn = ++historyTurn, list = $('histList'), more = $('histMore');
    if (reset) { historyBefore = null; list.textContent = '正在读取文件…'; }
    more.hidden = true;
    try {
      const params = new URLSearchParams({space, lane});
      if (historyBefore) params.set('before', historyBefore);
      const result = await api('/api/files?' + params);
      if (turn !== historyTurn || !isCurrent()) return;
      if (reset) list.replaceChildren();
      for (const row of result.items) {
        const group = document.createElement('section'), stamp = document.createElement('small');
        group.className = 'history-files';
        stamp.textContent = row.created + (row.lane ? ` · ${laneTitle(row.lane)}` : '');
        group.append(stamp); mount(group, row.files, true); list.append(group);
      }
      if (!list.children.length) list.textContent = '这里还没有文件。';
      historyBefore = result.before;
      more.hidden = !historyBefore; more.disabled = false; more.textContent = '加载更早的';
    } catch (error) {
      if (turn !== historyTurn || !isCurrent()) return;
      if (reset) list.textContent = '文件暂时无法读取';
      else { more.hidden = false; more.disabled = false; }
      toast(error.message);
    }
  }
  window.FileCards = {mount, sizeLabel, history, dragType, draggedFile};
})();
