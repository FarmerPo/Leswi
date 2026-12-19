'use strict';
// The memory-search model the light installer leaves out (user decision 2026-12-13): a line in the top bar
// while the weights are missing, and one small window with the size, the progress and the reason when a
// download fails. Nothing waits on it: without the weights search still matches keywords.
(() => {
  const mb = bytes => Math.round(bytes / 1048576);
  // The downloader sends a machine word, so the sentence is the window's own and follows its language.
  const SENTENCE = {
    network: '连不上下载服务器，请检查网络后重试。',
    http: '下载服务器暂时没有响应，稍后可以重试。',
    timeout: '下载超时了，已下载的部分会接着下。',
    stopped: '下载中断了，已下载的部分会接着下。',
    disk: '写不进磁盘，请检查剩余空间和权限。',
    size: '下载到的文件大小不对，已经丢掉，不会拿去用。',
    digest: '下载到的文件校验值不对，已经丢掉，不会拿去用。',
    folder: '模型放不进去，请检查磁盘空间或权限。',
    cancelled: '已取消下载。',
    failed: '没有下载到模型，请稍后重试。',
  };
  let timer = null, pending = null, drawn = '', closer = null;

  const progress = data => `<div class="upgrade-progress"><div class="bar"><i style="width:${data.percent}%"></i></div>
    <small><span>已下载</span> <span data-i18n-skip>${data.percent}% · ${mb(data.done)} MB / ${mb(data.total)} MB</span></small></div>`;

  const trouble = data => {
    if (SENTENCE[data.reason]) {
      const detail = data.detail ? ` <code data-i18n-skip>${esc(data.detail)}</code>` : '';
      return `<p class="error" role="alert">${esc(SENTENCE[data.reason])}${detail}</p>`;
    }
    return data.error ? `<p class="error" role="alert" data-i18n-skip>${esc(data.error)}</p>` : '';
  };

  function content(data) {
    const done = data.present, working = data.phase === 'working';
    return `<h2>记忆检索模型</h2>
      <p class="muted">Leswi 用这个 610 MB 的模型按意思找旧对话、章节和笔记。没有它的时候，搜索只能按关键词匹配，其它功能照常用。</p>
      ${working || data.present ? progress(data) : ''}
      ${trouble(data)}
      ${done ? '<p>下载好了，可以按意思搜索了。</p>' : ''}
      <p class="muted">文件取自 Qwen 官方发布的固定版本；下完先核对大小和 SHA-256，对不上就丢掉重新下。换一份来源也一样会核对。</p>
      <div class="actions">
        ${done || working ? '' : `<button type="button" class="primary" id="embedStart">${data.phase === 'failed' ? '重试' : '开始下载'}</button>`}
        ${working ? '<button type="button" class="ghost" id="embedStop">停止下载</button>' : ''}
        <button type="button" class="ghost" data-close>${done ? '关闭' : '稍后再说'}</button>
      </div>`;
  }

  function paint(data) {
    const btn = $('embedModelBtn');
    if (!btn) return;
    btn.hidden = !!data.present && data.phase !== 'working';
    btn.classList.toggle('ready', !!data.present);
    // A backdrop click hides the box in place. Another dialog replaces it entirely.
    const box = $('embedDownload');
    if (!box || $('modal').hidden) return;
    const html = content(data);
    if (html === drawn) return;
    drawn = html;
    box.innerHTML = html;
    if ($('embedStart')) $('embedStart').onclick = () => run('start');
    if ($('embedStop')) $('embedStop').onclick = () => run('cancel');
    box.querySelector('[data-close]').onclick = closer;
  }

  async function ask(doing) {
    try {
      return await act('embed_model', {do: doing});
    } catch (err) {
      return {phase: 'failed', reason: 'failed', error: err.message, percent: 0, done: 0, total: 1, present: false};
    }
  }

  function later(data) {
    clearTimeout(timer);
    if (document.hidden) return;  // the page looks again when it comes back
    if (data && data.present && data.phase !== 'working') return;  // the weights are here: nothing left to watch
    timer = setTimeout(poll, data && data.phase === 'working' ? 1200 : 6000);
  }

  function poll() {
    if (!pending) run('status');
  }

  async function run(doing) {
    // Opening again or taking an action supersedes an older reply and its next timer.
    const request = ask(doing);
    pending = request;
    const data = await request;
    if (pending !== request) return;
    pending = null;
    paint(data);
    later(data);
  }

  function start() {
    const btn = $('embedModelBtn');
    if (!btn) return;
    btn.onclick = () => dialog(`<div id="embedDownload"><p role="status">正在读取…</p>
      <div class="actions"><button type="button" class="ghost" data-close>稍后再说</button></div></div>`, close => {
      closer = close;
      drawn = '';
      run('status');
    });
    window.recheckEmbedModel = () => { if (!document.hidden && btn.hidden) poll(); };
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    poll();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
