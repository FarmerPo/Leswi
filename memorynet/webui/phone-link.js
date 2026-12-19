'use strict';

// Said before pairing (user 12-13): the phone sees the space's whole main chat, not only this project.
const PRIVACY = '手机能看这个工作空间主群聊最近 30 条消息和附件，其中可能有其他项目的消息。';
const LIMIT = '手机能派活；工作进度、停止任务、验收和从这台手机发起的单人开工申请只限当前项目的主群聊。';

$('openPhone').onclick = () => {
  const space = S.space.id;
  dialog('<div id="phoneLink" aria-live="polite">正在检查网络…</div>', close => {
    const box = $('phoneLink');
    let timer, revision = 0, last = '';
    const here = () => box.isConnected && !$('modal').hidden && S.space.id === space;
    const button = (id, label, primary = false) =>
      `<button type="button" id="${id}" class="${primary ? 'primary' : 'ghost'}">${label}</button>`;
    function draw(data) {
      const {peer, approved, url, space, project, power} = data;
      $('openPhone').classList.toggle('linked', !!url);
      const key = JSON.stringify([url, peer, approved, space, project, power, data.addresses, data.grant]);
      if (key !== last) {
        last = key;
        let content, actions = '';
        const {active = {threads: []}, options = [], keep} = data;
        const scope = `<b data-i18n-skip>${esc(space)} ／ ${esc(project)}</b>
          <p class="muted">${PRIVACY}</p>
          <p class="muted">${LIMIT}</p>
          <p class="muted">${keep ? '已允许切换工作空间时保持连接。切到陪伴、变更已授权项目或最大权限会断开。' : '切换工作空间、项目或改动最大权限会断开，授权最长两小时。'}</p>
          ${power?.length ? `<p class="notice">以下成员已开最大权限，手机派活也会生效。<br><b data-i18n-skip>${esc(power.join('、'))}</b></p>` : ''}`;
        if (!url) {
          const choices = data.addresses || [];
          content = `<h2>连接手机</h2>${scope}
            <h3>电脑的局域网地址</h3>
            ${choices.length ? `<select aria-label="电脑的局域网地址" id="phoneAddress">${choices.map(a => `<option>${esc(a)}</option>`).join('')}</select>
              <p class="muted">请使用可信的家庭或办公网络。手机和电脑要能相互访问。</p>`
            : '<p>没有找到局域网地址。请连接 Wi-Fi 或网线后重试。</p>'}`;
          actions = choices.length ? button('phoneStart', '开启配对', true) : button('phoneRetry', '重新检查', true);
        } else {
          actions = button('phoneEnd', '断开并关闭');
          const time = '<span id="phoneTime"></span>';
          if (approved) {
            const controls = active ? `
              ${keep ? '<p class="muted">如需添加空间，在电脑切到该工作空间，再打开「手机」。</p>' : button('phoneKeep', '切换工作空间时保持连接')}
              <details><summary>允许更多对话</summary>
                <p class="muted">允许后，手机可在所选附栏查看最近 30 条消息和附件、派活、答题和停止当前项目任务。开工和验收留在电脑。断开即取消全部授权。</p>
                <p>已允许的附栏</p><b data-i18n-skip>${esc(active.threads.map(t => t.title).join('、') || '—')}</b>
                ${options.length ? `<p><select id="phoneThread" aria-label="选择附栏">${options.map((o,i) => `<option value="${i}" data-i18n-skip>${esc(o.title)}</option>`).join('')}</select>
                  ${button('phoneAddThread', '允许所选附栏')}</p>` : ''}
                ${active.create ? '<p>已允许新建附栏</p>' : button('phoneNew', '允许手机在此空间新建附栏')}
              </details>` : `<p class="notice">当前空间尚未授权。下方是添加后的范围。</p>`;
            content = `<h2>手机已连接</h2><p>已授权 ${esc(peer)}，剩余 ${time}。</p>
              <p>已授权的工作空间</p><b data-i18n-skip>${esc((data.shared || [space]).join('、'))}</b>
              ${active ? '' : controls}${scope}${!data.grant ? '' : active ? controls : button('phoneAddSpace', '允许当前空间的主群聊', true)}
              <p class="muted">手机重开时请用同一浏览器和下方网址。用完请在这里断开。</p><strong class="address">${esc(url)}</strong><p>请勿分享这个网址。</p>`;
          } else if (peer) {
            content = `<h2>确认是你的手机</h2>${scope}
              <p>来自 ${esc(peer)} 的申请还剩 ${time}。请在这里输入手机上显示的六位配对码。</p>
              <input id="phoneCode" aria-label="手机上的六位配对码" inputmode="numeric" autocomplete="off" type="text" maxlength="6">`;
            actions += button('phoneAllow', '允许这台手机', true);
          } else {
            content = `<h2>用手机相机扫码</h2>
              <p>连接同一个局域网，扫码或在浏览器输入下方地址。请在 ${time} 内完成配对。</p>
              <p class="muted">${PRIVACY}</p>
              <p class="muted">${LIMIT}</p>
              <p class="notice">首次扫码可能显示安全警告。请先核对网址和证书指纹，无法核对就停止连接。</p>
              <canvas id="phoneQR" width="198" height="198" aria-label="手机连接二维码"></canvas>
              <strong class="address">${esc(url)}</strong>
              <p class="muted">本次临时证书的 SHA-256 指纹</p>
              <code data-i18n-skip>${esc(data.fingerprint).split(':').reduce((rows, b, i) => {
                if (!(i % 8)) rows.push([]);
                rows[rows.length - 1].push(b); return rows;
              }, []).map(row => row.join(':')).join('<br>')}</code>
              <p>手机点「申请连接」，再把六位配对码输到电脑上。</p>
              <details><summary>手机打不开地址</summary><p class="muted">检查两端是否在同一网络、访客网络是否隔离了设备，以及 Windows 防火墙是否允许专用网络连接。多网卡时可关闭配对后换一个地址。</p></details>`;
          }
        }
        box.innerHTML = content + '<p class="error" role="alert" id="phoneError"></p><div class="actions">'
          + button('phoneDone', '收起') + actions + '</div>';
        if (data.qr) {
          const ctx = $('phoneQR').getContext('2d');
          ctx.fillStyle = 'white'; ctx.fillRect(0, 0, 198, 198);
          ctx.fillStyle = 'black';
          data.qr.forEach((row, y) => [...row].forEach((bit, x) => {
            if (bit === '1') ctx.fillRect((x + 4) * 6, (y + 4) * 6, 6, 6);
          }));
        }
        $('phoneDone').onclick = close;
        if ($('phoneStart')) $('phoneStart').onclick = () => update('open', {address: $('phoneAddress').value});
        if ($('phoneRetry')) $('phoneRetry').onclick = () => update();
        if ($('phoneEnd')) $('phoneEnd').onclick = () => update('close');
        const extend = (kind, lane) => update('extend', {kind, grant: data.grant, lane});
        if ($('phoneKeep')) $('phoneKeep').onclick = () => extend('keep');
        if ($('phoneAddSpace')) $('phoneAddSpace').onclick = () => extend('space');
        if ($('phoneNew')) $('phoneNew').onclick = () => extend('new');
        if ($('phoneAddThread')) $('phoneAddThread').onclick = () => extend('thread', options[$('phoneThread').selectedIndex].lane);
        if ($('phoneAllow')) {
          $('phoneAllow').onclick = () => update('approve', {code: $('phoneCode').value.trim()});
          $('phoneCode').onkeydown = e => { if (e.key === 'Enter') $('phoneAllow').click(); };
          $('phoneCode').focus();
        }
      }
      if ($('phoneTime')) $('phoneTime').textContent = Math.floor(data.seconds / 60) + ' 分 ' + data.seconds % 60 + ' 秒';
    }
    async function update(action = 'status', body = {}) {
      if (!here()) return;
      clearTimeout(timer);
      const turn = ++revision;
      try {
        const data = await act('phone', {space, do: action, ...body});
        if (turn !== revision || !here()) return;
        if (action === 'close') {
          $('openPhone').classList.remove('linked');
          close();
          return;
        }
        draw(data);
        if (data.url) timer = setTimeout(update, 1500);
      } catch (e) {
        if (turn !== revision || !here()) return;
        if ($('phoneError')) {
          $('phoneError').textContent = e.message;
          if (action !== 'open') timer = setTimeout(update, 2000);
        } else {
          box.textContent = e.message;
          box.insertAdjacentHTML('beforeend', '<div class="actions">' + button('phoneDone', '关闭') + '</div>');
          $('phoneDone').onclick = close;
        }
      }
    }
    update();
  });
};
