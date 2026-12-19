// The newest imported chat, shown as the opening history of her single window (user 12-03): normal bubbles with
// their original time and an 导入 tag, then a line where the chat in Leswi begins. Read-only: nothing here is sent,
// replied to or counted as a round; a voice plays only when the user presses it.
window.ImportedTranscript = (() => {
  const shown = new Map();  // space -> the last answer, so reopening the window does not ask again

  async function load(space) {
    try {
      const data = await api(spacePath('/api/imported-transcript', space));
      shown.set(space, data);
      return data;
    } catch (e) { return shown.get(space) || {items: []}; }
  }

  // The server already gives the user's local clock (imported_transcript.shown_time), the same day the model is held to.
  function when(stamp) {
    const m = String(stamp || '').match(/^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)/);
    return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}` : String(stamp);
  }

  function mediaUrl(space, line, index) {
    return spacePath(`/api/imported-media/${line}/${index}?t=${encodeURIComponent(TOKEN)}`, space);
  }

  function media(space, item) {
    return item.media.map(ref => {
      if (!ref.stored) return `<div class="files">（${ref.kind === 'voice' ? '语音' : ref.kind === 'sticker' ? '表情' : '图片'}没有存下来）</div>`;
      const url = esc(mediaUrl(space, item.line, ref.index));
      if (ref.kind === 'voice') {
        return ref.playable ? `<audio class="imported-voice" controls preload="none" src="${url}"></audio>`
                            : '<div class="files imported-voice-off">▶ 语音（原声已存，暂时还不能播放）</div>';
      }
      if (ref.kind === 'image' || ref.kind === 'sticker') {
        return `<div class="pics"><figure><img src="${url}" alt="${ref.kind === 'sticker' ? '表情' : '图片'}" data-i18n-alt data-full="${url}"></figure></div>`;
      }
      return '<div class="files">（附件）</div>';
    }).join('');
  }

  function bubble(space, item) {
    const el = document.createElement('div');
    el.dataset.importKey = item.key;
    const stamp = `<span class="when">${item.sent_at ? asWritten(when(item.sent_at)) : '<span>原时间不详</span>'} <span>· 导入</span></span>`;
    if (item.role === 'user') {
      el.className = 'msg user imported';
      el.innerHTML = `<div><div class="files">${stamp}</div>${media(space, item)}`
        + (item.text ? `<div class="bubble">${esc(item.text)}</div>` : '') + '</div>';
    } else {
      el.className = 'msg ai imported';
      const who = item.role === 'ta' ? `${avatar(item.member, 26)}<span class="nm">${esc(label(item.member))}</span>`
                                     : `<span class="nm">${esc(item.speaker)}</span>`;
      el.innerHTML = `<div class="who">${who} ${stamp}</div>${media(space, item)}`
        + (item.text ? `<div class="md">${escLines(item.text)}</div>` : '');
    }
    el.querySelectorAll('.pics img').forEach(img => img.onclick = () => Viewer.open(img));
    return el;
  }

  // One block in the thread: it counts as one line there and scrolls away whole once the new chat grows long.
  function element(space, data) {
    if (!data || !data.items || !data.items.length) return null;
    const box = document.createElement('div');
    box.className = 'imported-transcript';
    const head = document.createElement('div');
    head.className = 'msg note kept';
    head.textContent = `以下是导入的最近 ${data.items.length} 条聊天，保留原来的时间`;
    box.append(head, ...data.items.map(item => bubble(space, item)));
    const tail = document.createElement('div');
    tail.className = 'msg note kept imported-divider';
    tail.textContent = '以下是在这里的新聊天';
    box.append(tail);
    return box;
  }

  // Switching away or redrawing the thread stops a voice still playing.
  function stop() { document.querySelectorAll('.imported-voice').forEach(a => a.pause()); }

  return {load, element, stop, mediaUrl};
})();
