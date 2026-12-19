"""Theme comfort regressions: production styles and controls, synthetic local APIs."""
from unittest.mock import patch

from tests import test_b_layout_ui as layout


COLOR_CHECK = r'''
    const resolveColor = name => {
      const probe=document.createElement('span');probe.style.color='var('+name+')';
      document.body.appendChild(probe);const result=getComputedStyle(probe).color;probe.remove();return result;
    };
    const luminance = color => {
      const rgb=color.match(/[\d.]+/g).slice(0,3).map(Number).map(v=>v/255)
        .map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
      return .2126*rgb[0]+.7152*rgb[1]+.0722*rgb[2];
    };
    const contrast=(a,b)=>{const x=luminance(a),y=luminance(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);};
    const colorPairs=[['--text','--bg'],['--text-hi','--bg'],['--muted','--bg'],['--faint','--bg'],
      ['--text','--card'],['--text-hi','--card'],['--muted','--card'],['--faint','--side'],
      ['--text','--user'],['--text-hi','--user'],['--text','--raised'],['--code','--code-bg'],
      ['--accent','--bg'],['--accent','--card']];
    for(const [fg,bg] of colorPairs){
      const ratio=contrast(resolveColor(fg),resolveColor(bg));
      check(ratio>=4.5,theme+' '+fg+'/'+bg+' 文字对比不足 '+ratio);
    }
    const bg=getComputedStyle($('main')).backgroundColor;
    check(bg===resolveColor('--bg'),'中间背景没使用主题变量');
    if(theme==='light'){
      check(luminance(bg)>=.8&&luminance(bg)<=.90,'浅色聊天区又接近纯白或变得太暗');
      check(luminance(getComputedStyle($('composer')).backgroundColor)<=.93,'输入区比聊天区刺眼');
      check(resolveColor('--text')==='rgb(34, 40, 51)','浅色文字被无关调整');
    }else{
      check(luminance(resolveColor('--text'))<=.65,'深色正文字又过亮');
      check(luminance(resolveColor('--text-hi'))<=.72,'深色标题又接近纯白');
      check(luminance(resolveColor('--text-hi'))>luminance(resolveColor('--text')),'标题丢了亮度层次');
      check(resolveColor('--code')===resolveColor('--text'),'代码字色没有跟随柔和正文');
      check(resolveColor('--press')===resolveColor('--text-hi'),'悬停按钮仍跳成纯白');
    }
    const sample=messageEl({id:880,member:'gpt',text:'## 阅读示例\n\n正文和 **重点**，以及 `inline_code`。\n\n```text\nblock_code\n```',created:'2026-12-06 14:35'});
    $('thread').appendChild(sample);
    check(getComputedStyle(sample.querySelector('.md')).color===resolveColor('--text'),'实际成员消息未使用柔和正文');
    check(getComputedStyle(sample.querySelector('h2')).color===resolveColor('--text-hi'),'实际标题未使用柔和标题');
    check(getComputedStyle(sample.querySelector('pre code')).color===resolveColor('--code'),'实际代码未使用柔和代码字');
    check(getComputedStyle($('input')).color===resolveColor('--text'),'输入字色未跟随正文');
    for(const companion of [true,false]){
      $('app').classList.toggle('companion-bubbles',companion);
      await frame();
      const md=sample.querySelector('.md');
      check(getComputedStyle(md).color===resolveColor(companion?'--text-hi':'--text'),'陪伴/工作消息字色未同步');
      if(companion)check(contrast(getComputedStyle(md).color,getComputedStyle(md).backgroundColor)>=4.5,'陪伴气泡不可读');
    }
    sample.remove();
'''


class SoftThemeUITests(layout.BLayoutTests):
    def test_b_layout_light_dark_sections_and_real_controls(self):
        marker = 'applyTheme(theme);await frame();'
        self.assertEqual(layout.CHECK.count(marker), 1)
        # Keep all existing action and geometry assertions; only add colour checks.
        with patch.object(layout, 'CHECK', layout.CHECK.replace(marker, marker + COLOR_CHECK)):
            super().test_b_layout_light_dark_sections_and_real_controls()
