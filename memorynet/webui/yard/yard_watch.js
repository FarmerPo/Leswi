// The home window's text monitor (user 2026-11-16): who is doing what and for how long, so a lost connection shows.
// Shown with F3, like the test panel (user 11-14: nothing stays on the screen unless asked for).
// Reads /api/yard/watch (web_yard.watch) every two seconds; opened without Leswi's token (tests, a page on its own) it
// does nothing. Not part of the baked yard (yard_cache.SOURCES): changing it never re-bakes anything.
const EVERY = 2000, LATE = 8;   // seconds without an answer before the line says the link is down
const token = (() => {
  const own = new URL(location.href).searchParams.get('t');
  if (own) return own;
  try { return window.parent !== window && window.parent.location.origin === location.origin ? new URL(window.parent.location.href).searchParams.get('t') : null; }
  catch { return null; }
})();

const css = `#yard-watch{position:fixed;right:12px;top:12px;z-index:12;max-width:340px;color:#f4f1ea;font:12px/1.5 "Microsoft YaHei",sans-serif;
background:#14181cb8;border-radius:8px;box-shadow:0 2px 10px #0006;user-select:text}
#yard-watch>button{display:block;width:100%;border:0;background:transparent;color:inherit;font:inherit;text-align:left;padding:6px 10px;cursor:pointer}
#yard-watch>button b{font-weight:600}#yard-watch .link{float:right;opacity:.85}
#yard-watch .ok{color:#9be59b}#yard-watch .bad{color:#ff9b8f}#yard-watch .dim{opacity:.6}
#yard-watch ol{list-style:none;margin:0;padding:0 10px 8px}#yard-watch li{padding:4px 0;border-top:1px solid #ffffff1a}
#yard-watch li b{font-weight:600}#yard-watch small{display:block;opacity:.75;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#yard-watch.closed ol{display:none}
body:not(.yard-debug) #yard-watch,body.yard-ui-hidden #yard-watch{display:none!important}`;   /* (user 11-14: nothing stays on the screen -- F3 shows it with the test panel) */

const span = s => s == null ? '' : s < 60 ? `${Math.max(0, Math.round(s))} 秒` : s < 3600 ? `${Math.floor(s / 60)} 分 ${Math.round(s % 60)} 秒` : `${Math.floor(s / 3600)} 小时 ${Math.floor(s % 3600 / 60)} 分`;
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);

function line(m) {
  const busy = m.state !== '空闲' && m.state !== '排队';
  const head = `<b>${esc(m.label)}</b> · ${esc(m.state)}${busy && m.seconds != null ? ' ' + span(m.seconds) : ''}`
    + (m.thinking != null ? ` · 正在思考 ${span(m.thinking)}` : '')
    + (m.calls ? ` · 已调用模型 ${m.calls} 次` : '') + (m.queued ? ` · 还有 ${m.queued} 次唤醒在等` : '')
    + (m.at_desk && m.state !== '在桌前干活' ? ' · 在桌前' : '');
  const said = m.state.startsWith('在家') ? '因为：' : /^正在/.test(m.doing || '') ? '' : '正在：';
  const doing = m.doing ? `<small title="${esc(m.doing)}">${said}${esc(m.doing)}</small>` : '';
  const quiet = m.quiet != null && m.quiet >= 60 ? `<small class="bad">${span(m.quiet)}没有新活动</small>` : '';
  const h = m.last_home;
  const last = h ? `<small class="dim" title="${esc(h.reason)}">上次在家：${span(h.ago)}前 · 用了 ${span(h.seconds)} · 调用 ${h.calls} 次`
    + (h.error ? `</small><small class="bad">出错：${esc(h.error)}` : '') + '</small>' : '';
  return `<li>${head}${doing}${quiet}${last}</li>`;
}

function start() {
  const style = document.createElement('style'); style.textContent = css; document.head.append(style);
  const box = document.createElement('div'); box.id = 'yard-watch';
  box.classList.toggle('closed', localStorage.getItem('leswi-yard-watch') === 'closed');
  box.innerHTML = '<button type="button" aria-expanded="true"><b>成员动态</b><span class="link"></span></button><ol></ol>';
  document.body.append(box);
  const toggle = box.firstElementChild, link = toggle.querySelector('.link'), list = box.querySelector('ol');
  toggle.onclick = () => {
    box.classList.toggle('closed');
    localStorage.setItem('leswi-yard-watch', box.classList.contains('closed') ? 'closed' : 'open');
    toggle.setAttribute('aria-expanded', String(!box.classList.contains('closed')));
  };
  const started = Date.now();
  let answered = 0, busy = false;   // answered stays 0 when it never got through (wrong token, Leswi not listening yet)
  const status = () => {
    const late = (Date.now() - (answered || started)) / 1000;   // said plainly either way: red "连不上", not "connecting" forever
    if (late > LATE) { link.className = 'link bad'; link.textContent = `连不上 Leswi（${span(late)}没有回应）`; }
    else if (!answered && !link.textContent) { link.className = 'link dim'; link.textContent = '正在连接 Leswi…'; }
  };
  async function poll() {
    if (document.hidden || !document.body.classList.contains('yard-debug') || document.body.classList.contains('yard-ui-hidden')) return;
    if (busy) { status(); return; }
    busy = true;
    try {
      const url = new URL('/api/yard/watch', location.href); url.searchParams.set('t', token);
      const res = await fetch(url, { cache: 'no-store' });
      if (res.status === 404) {   // (the page comes from the source, the running Leswi may be older: it answers, without this)
        answered = Date.now(); link.className = 'link dim'; link.textContent = '已连接 · 这一版 Leswi 还没有成员动态，发布后可用';
        list.innerHTML = ''; return;
      }
      if (!res.ok) throw Error(String(res.status));
      const data = await res.json();
      answered = Date.now();
      const working = data.members.filter(m => !['空闲', '排队'].includes(m.state)).length;
      link.className = 'link ' + (data.home_open && !data.paused ? 'ok' : 'bad');
      link.textContent = `已连接 · ${data.paused ? '家已暂停' : data.home_open ? '家开着' : '家关着'} · ${working} 人在忙`;
      list.innerHTML = data.members.map(line).join('');
    } catch { status(); }
    finally { busy = false; }
  }
  new MutationObserver(poll).observe(document.body, { attributes: true, attributeFilter: ['class'] });
  poll(); setInterval(poll, EVERY);
}

if (token) start();
