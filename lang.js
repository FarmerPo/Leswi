// 页面默认英文；中文写在元素的 data-zh / data-zh-aria / data-zh-alt 里，截图换成 data-zh-src / data-zh-href。
// 选择顺序：网址 ?lang=zh|en → 上次的选择 → 英文。
(function () {
  var KEY = 'leswi-site-lang';
  // 中文属性名 → 要换的属性（data-zh 换正文，单独处理）
  var ATTRS = { 'data-zh-aria': 'aria-label', 'data-zh-alt': 'alt', 'data-zh-src': 'src', 'data-zh-href': 'href' };
  var nodes = document.querySelectorAll('[data-zh], [data-zh-aria], [data-zh-alt], [data-zh-src], [data-zh-href]');
  var en = [];

  // 先记下英文原文，切回英文时用
  nodes.forEach(function (el, i) {
    var kept = { text: el.tagName === 'META' ? el.getAttribute('content') : el.innerHTML };
    for (var zh in ATTRS) kept[zh] = el.getAttribute(ATTRS[zh]);
    en[i] = kept;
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
      for (var name in ATTRS) {
        if (el.hasAttribute(name)) el.setAttribute(ATTRS[name], zh ? el.getAttribute(name) : en[i][name]);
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
