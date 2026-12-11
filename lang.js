// 页面默认英文；中文写在元素的 data-zh / data-zh-aria 里。
// 选择顺序：网址 ?lang=zh|en → 上次的选择 → 英文。
(function () {
  var KEY = 'leswi-site-lang';
  var nodes = document.querySelectorAll('[data-zh], [data-zh-aria]');
  var en = [];

  // 先记下英文原文，切回英文时用
  nodes.forEach(function (el, i) {
    en[i] = {
      text: el.tagName === 'META' ? el.getAttribute('content') : el.innerHTML,
      aria: el.getAttribute('aria-label')
    };
  });

  function apply(lang) {
    var zh = lang === 'zh';
    document.documentElement.lang = zh ? 'zh-CN' : 'en';
    nodes.forEach(function (el, i) {
      if (el.hasAttribute('data-zh')) {
        var text = zh ? el.getAttribute('data-zh') : en[i].text;
        if (el.tagName === 'META') el.setAttribute('content', text);
        else el.innerHTML = text;
      }
      if (el.hasAttribute('data-zh-aria')) {
        el.setAttribute('aria-label', zh ? el.getAttribute('data-zh-aria') : en[i].aria);
      }
    });
  }

  function saved() {
    var q = new URLSearchParams(location.search).get('lang');
    if (q === 'zh' || q === 'en') return q;
    try { return localStorage.getItem(KEY) === 'zh' ? 'zh' : 'en'; } catch (e) { return 'en'; }
  }

  var current = saved();
  if (current === 'zh') apply('zh');

  document.getElementById('lang-toggle').addEventListener('click', function () {
    current = current === 'zh' ? 'en' : 'zh';
    apply(current);
    try { localStorage.setItem(KEY, current); } catch (e) {}
  });
})();
