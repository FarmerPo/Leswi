// 新消息出现在下面，但不把你从正在读的地方拽走（用户 2026-11-19）。
// 以前靠「离底部 120 像素以内」猜你想不想跟着（app.js 的 nearBottom），往上滚两行读长回复就会被拽回底部，
// 看起来像页面自己跳走了。这里改成只看真实的滚动位置：滚到最下面才跟随，否则原地不动，
// 只在输入框上方报「↓ 几条新消息」（跟微信一样只说条数），点一下才下去。
// 另一条（用户 11-19 10:55）：还在写的字不算一条。成员打字时那一段是带 writing 的草稿气泡（app.js 的
// showPartial），字一直在往里灌；只有它写完换成正消息（或者报告另起一条）时才 +1。
(function () {
  'use strict';
  if (window.Reading) return;

  const NEAR = 8;                       // 真到底，不是 120 像素的猜测
  const state = { follow: true, unread: 0 };
  let pill = null, label = null, scrollHeight = 0, viewHeight = 0;

  const box = () => document.getElementById('scroller');
  const thread = () => document.getElementById('thread');

  function atBottom() {
    const s = box();
    if (!s) return true;
    return s.scrollHeight - s.scrollTop - s.clientHeight <= NEAR;
  }

  // 没有新消息、但往上翻得远了，也给一个圆的「↓」，点一下回到最下面（用户 11-19 11:22）。
  // 只翻上去两三行不出，免得一碰滚轮就冒出来。
  const FAR = 200;
  function far() {
    const s = box();
    return !!s && s.scrollHeight - s.scrollTop - s.clientHeight > FAR;
  }

  function paint() {
    if (!pill || !label) return;
    const n = state.unread;
    if (n > 0) {
      // 只写条数，不带「下面还有」这类解释；向下的箭头由 style.css 的 ::before 画，
      // 窄到要省略时省略号只吃文字，箭头不会被切掉。
      const text = `${n} 条新消息`;
      if (label.textContent !== text) label.textContent = text;
      label.classList.remove('round');
      label.title = '跳到最新消息';
      if (pill.hidden) pill.hidden = false;
    } else if (!state.follow && far()) {
      if (label.textContent) label.textContent = '';
      label.classList.add('round');
      label.title = '回到最下面';
      if (pill.hidden) pill.hidden = false;
    } else if (!pill.hidden) {
      pill.hidden = true;
    }
  }

  // app.js 里 toBottom() 是唯一滚到底的入口，换掉它：没跟着就不滚，只记一条未读。
  const realToBottom = window.toBottom;
  function layoutChanged(s) {
    const height = s.scrollHeight, view = s.clientHeight;
    const changed = height !== scrollHeight || view !== viewHeight;
    scrollHeight = height; viewHeight = view;
    return changed;
  }

  function jump() {
    state.follow = true;
    state.unread = 0;
    paint();
    const s = box();
    if (typeof realToBottom === 'function') realToBottom();
    else if (s) s.scrollTop = s.scrollHeight;
    if (s) layoutChanged(s);
  }
  window.toBottom = function (force) {
    if (force || state.follow) jump();
  };

  // A resize may clamp or re-anchor scrollTop and dispatch scroll before ResizeObserver.
  function followLayout(s) {
    if (layoutChanged(s) && state.follow && !atBottom()) jump();
  }

  function onScroll() {
    const s = box();
    if (s) followLayout(s);
    const at = atBottom();
    state.follow = at;
    if (at) state.unread = 0;
    paint();
  }

  function bump(n) {
    if (!n || state.follow) return;
    state.unread += n;
    paint();
  }

  function mount() {
    const wrap = document.getElementById('composerWrap');
    if (!wrap) return;
    pill = document.getElementById('newBelow');
    if (!pill) {                        // 老页面没有这一行时自己补上，不靠 index.html 里先写好
      pill = document.createElement('div');
      pill.id = 'newBelow';
      wrap.insertBefore(pill, wrap.firstChild);
    }
    label = pill.querySelector('button');
    if (!label) {
      label = document.createElement('button');
      label.type = 'button';
      pill.appendChild(label);
    }
    pill.hidden = true;
    label.setAttribute('aria-label', '回到最下面');
    label.onclick = () => { jump(); label.blur(); };
  }

  function start() {
    mount();
    const s = box();
    if (s) {
      layoutChanged(s);
      s.addEventListener('scroll', onScroll, { passive: true });
      s.addEventListener('wheel', e => {
        if (e.deltaY < 0 && !e.ctrlKey && s.scrollTop > 0) state.follow = false;
      }, { passive: true });
    }
    const t = thread();
    // Only defer offscreen work during a horizontal drag at the live end.
    // Leave history reading alone, and restore exact heights once the drag stops.
    if (t && s && window.ResizeObserver) {
      let width = window.innerWidth, settle;
      window.addEventListener('resize', () => {
        const next = window.innerWidth;
        if (next === width) return;
        width = next;
        if (!state.follow || t.childElementCount <= 6) return;
        t.classList.add('resizing-chat');
        clearTimeout(settle);
        settle = setTimeout(() => t.classList.remove('resizing-chat'), 150);
      });
    }
    if (t && window.MutationObserver) {
      new MutationObserver(records => {
        // 整个聊天被清空重铺（换空间、重开软件）就当从头看：跟到底，不攒未读
        if (!t.childElementCount) { state.follow = true; state.unread = 0; paint(); return; }
        let added = 0;
        for (const r of records) {
          for (const n of r.addedNodes) {
            if (n.nodeType !== 1) continue;
            // 「更早的消息可以点历史」那一行不是新消息
            if (n.classList && n.classList.contains('older')) continue;
            // 还在写的不算一条：草稿气泡的字一直在变，写完换成正消息时会作为新节点再进来一次，那时才计。
            if (n.classList && n.classList.contains('writing')) continue;
            added++;
          }
        }
        bump(added);
      }).observe(t, { childList: true });
    }
    // 跟着的时候，后来变高的内容（图片载完、代码块排版）也要跟到底（用户 11-19 21:37：从附栏切回主栏，
    // 聊天停在上面一截）。以前只在加消息那一刻滚一次，图片晚到撑高了页面就不在底了；只有往上翻过才不跟。
    if (s && window.ResizeObserver) {
      const keep = new ResizeObserver(() => {
        followLayout(s);
        paint();
      });
      for (const el of [s, t, document.getElementById('working')]) if (el) keep.observe(el);
    }
    // 自己发的话一定带你下去（Enter、纸飞机都算）；这是你要的动作，不是软件在猜。
    const input = document.getElementById('input');
    if (input) input.addEventListener('keydown', e => {
      if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
      // 等 app.js 的发送处理跑完：@ 选人时它也会 preventDefault，那种 Enter 不算发送
      setTimeout(() => { if (e.defaultPrevented) jump(); }, 0);
    });
    const send = document.getElementById('send');
    if (send) send.addEventListener('click', () => jump());
    state.follow = atBottom();
    paint();
  }

  window.Reading = {
    follow: () => state.follow,
    unread: () => state.unread,
    atBottom,
    jump,
    rescan: onScroll,                   // 外部改了高度后重新量一次
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
