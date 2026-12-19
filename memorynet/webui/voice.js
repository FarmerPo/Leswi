'use strict';
window.VoiceUI = (() => {
  const bar = $('voiceBar'), status = $('voiceStatus'), record = $('voiceRecord'), input = $('input');
  let room, pending, config, epoch = 0;
  const message = text => { status.textContent = text; };
  const call = (space, action, body) => act('voice_' + action, {space, ...body});
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

  function render() {
    const active = Boolean(pending), recording = pending?.phase === 'recording';
    bar.hidden = !config?.sensevoice;
    record.toggleAttribute('data-recording', recording);
    record.setAttribute('aria-disabled', String(active && !recording));
    record.title = recording ? '停止并发送' : '录音';
    record.setAttribute('aria-label', record.title);
    record.firstElementChild.toggleAttribute('hidden', recording);
    record.lastElementChild.toggleAttribute('hidden', !recording);
    $('voiceCancel').hidden = !active;
    input.readOnly = $('send').inert = active;
    $('composer').classList.toggle('voice-active', active);
  }

  function release(job) {
    clearTimeout(job.timer);
    job.stream?.getTracks().forEach(track => track.stop());
    job.node?.disconnect();
    if (job.context && job.context.state !== 'closed') job.context.close().catch(() => {});
  }

  function cancel(text = '语音已取消。') {
    const job = pending;
    if (!job) return;
    pending = null;
    release(job);
    if (job.id) call(job.space, 'cancel', {id: job.id}).catch(() => {});
    const restoreFocus = document.activeElement === $('voiceCancel');
    render();
    message(text);
    if (restoreFocus) record.focus();
  }

  function show(space) {
    const next = space?.life === 'single' ? space.id : undefined;
    if (room === next) return;
    // The server cancels unsent recordings on a room switch; a saved message's reply keeps running.
    if (pending) release(pending);
    pending = null;
    room = next;
    config = null;
    message('');
    render();
    const turn = ++epoch;
    if (room !== undefined) refresh(turn);
  }

  async function refresh(turn = epoch) {
    try {
      const data = await call(room, 'config');
      if (turn !== epoch) return;
      config = data;
      render();
    } catch (error) {
      if (turn === epoch) message(error.message);
    }
  }

  function wav(chunks, count, rate) {
    const buffer = new ArrayBuffer(44 + count * 2), header = new DataView(buffer);
    const word = (offset, value) => Array.from(value, (c, i) => header.setUint8(offset + i, c.charCodeAt(0)));
    word(0, 'RIFF'); header.setUint32(4, 36 + count * 2, true); word(8, 'WAVE');
    word(12, 'fmt '); header.setUint32(16, 16, true); header.setUint16(20, 1, true);
    header.setUint16(22, 1, true); header.setUint32(24, rate, true); header.setUint32(28, rate * 2, true);
    header.setUint16(32, 2, true); header.setUint16(34, 16, true);
    word(36, 'data'); header.setUint32(40, count * 2, true);
    let at = 44;
    for (const chunk of chunks) {
      for (const sample of chunk) {
        const clipped = Math.max(-1, Math.min(1, sample));
        header.setInt16(at, clipped * (clipped < 0 ? 32768 : 32767), true);
        at += 2;
      }
    }
    return buffer;
  }

  async function submit(job, buffer) {
    if (pending !== job) return;
    if (buffer.byteLength > config.max_bytes) throw new Error('语音文件太大，最多 6 MiB。');
    job.phase = 'transcribing';
    render();
    message('正在本机识别语音…');
    const bytes = new Uint8Array(buffer), parts = [];
    for (let i = 0; i < bytes.length; i += 0x4000) parts.push(String.fromCharCode(...bytes.subarray(i, i + 0x4000)));
    await call(job.space, 'submit', {id: job.id, audio: btoa(parts.join(''))});
    while (pending === job) {
      const result = await call(job.space, 'status', {id: job.id});
      if (pending !== job) return;
      if (result.state === 'error') throw new Error(result.error);
      if (['done', 'cancelled'].includes(result.state)) {
        pending = null;
        render();
        message(result.state === 'done' ? '' : '语音已取消。');
        return;
      }
      if (result.state === 'replying') message('角色正在回复…');
      await delay(450);
    }
  }

  async function begin(job) {
    pending = job;
    render();
    const {id} = await call(job.space, 'begin');
    job.id = id;
    if (pending === job) return true;
    call(job.space, 'cancel', {id}).catch(() => {});
    return false;
  }

  function errorText(error) {
    if (['NotAllowedError', 'SecurityError'].includes(error.name)) return '没有麦克风权限，请在系统设置中允许录音。';
    if (['NotFoundError', 'DevicesNotFoundError'].includes(error.name)) return '没有找到麦克风。';
    if (error.name === 'NotReadableError') return '麦克风正在使用或无法打开。';
    return error.message;
  }

  async function start() {
    if (pending || !config?.sensevoice) return;
    const job = {space: room, phase: 'starting', chunks: [], frames: 0};
    try {
      message('正在打开麦克风…');
      if (!await begin(job)) return;
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('这个窗口无法打开麦克风。');
      job.stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1}, video: false});
      if (pending !== job) { release(job); return; }
      job.context = new AudioContext({sampleRate: 16000});
      const input = job.context.createMediaStreamSource(job.stream);
      job.node = job.context.createScriptProcessor(2048, 1, 1);
      job.node.onaudioprocess = event => {
        if (pending !== job || job.phase !== 'recording') return;
        const remaining = config.max_seconds * job.context.sampleRate - job.frames;
        const chunk = event.inputBuffer.getChannelData(0).slice(0, remaining);
        job.chunks.push(chunk);
        job.frames += chunk.length;
        if (job.frames >= config.max_seconds * job.context.sampleRate) stop();
      };
      input.connect(job.node);
      job.node.connect(job.context.destination); // output is silent; keeps the recorder processing
      await job.context.resume();
      if (pending !== job) return;
      job.phase = 'recording';
      job.timer = setTimeout(stop, config.max_seconds * 1000);
      message('正在录音…');
      render();
    } catch (error) {
      if (pending === job) cancel(errorText(error));
    }
  }

  async function stop() {
    const job = pending;
    if (job?.phase !== 'recording') return;
    job.phase = 'transcribing';
    release(job);
    try {
      if (!job.frames) throw new Error('没有录到声音，请重新录制。');
      await submit(job, wav(job.chunks, job.frames, job.context.sampleRate));
    } catch (error) {
      if (pending === job) cancel(errorText(error));
    }
  }

  // Settings and the new-companion voice page share this panel; the caller decides when it is visible.
  function setupTuning(section, space, select, data) {
    if (!data.tuning) return null;
    const sliders = [...section.querySelectorAll('input[type="range"]')];
    const preview = section.querySelector('[data-tune="preview"]'), previewLabel = preview.lastElementChild;
    const reset = section.querySelector('[data-tune="reset"]'), save = section.querySelector('[data-tune="save"]');
    const status = section.querySelector('[data-tune="status"]');
    const draft = () => Object.fromEntries(sliders.map(slider => [slider.name, slider.valueAsNumber]));
    const shown = () => section.isConnected && !section.closest('[hidden]');
    // saving: the confirm is on its way, nothing may change. locked: the caller is leaving the page.
    // previewing: a preview is being generated; sliders and reset stay usable so the user can move on from it.
    let saved = data.tuning, saving = false, locked = false, previewing = false, sample;

    function update() {
      const off = saving || locked || !data.tuning_available;
      for (const slider of sliders) {
        const value = slider.valueAsNumber;
        const label = slider.name === 'speed' ? (value / 100).toFixed(2) + '×' : (value > 0 ? '+' : '') + value;
        slider.parentElement.querySelector('output').textContent = label;
        slider.setAttribute('aria-valuetext', label);
        slider.disabled = off;
      }
      // Bundled voices preview from their recorded samples; only the cloned voice needs the local engine.
      preview.disabled = off || previewing || (select.value === 'clone' && !data.voices.clone);
      reset.disabled = off || sliders.every(slider => slider.value === slider.defaultValue);
      save.disabled = off || sliders.every(slider => slider.valueAsNumber === saved[slider.name]);
      previewLabel.textContent = sample && !sample.paused && !sample.ended ? '暂停' : '试听';
    }

    // Stopping also voids a preview still being generated, so it cannot start playing after the user moved on.
    let ticket = 0;
    function stop() {
      ticket++;
      sample?.pause();
      if (previewing) {
        previewing = false;
        status.textContent = '';
      }
      update();
    }

    for (const slider of sliders) {
      slider.value = saved[slider.name];
      slider.oninput = () => { stop(); status.textContent = ''; update(); };
    }
    select.addEventListener('change', stop);
    if (!data.tuning_available) status.textContent = '本机缺少 FFmpeg，暂时无法调音。';
    update();

    reset.onclick = () => {
      stop();
      for (const slider of sliders) slider.value = slider.defaultValue;
      status.textContent = '';
      update();
    };
    preview.onclick = async () => {
      if (sample && !sample.paused && !sample.ended) { sample.pause(); return; }
      const selection = select.value;
      const tuning = draft();
      const mine = ++ticket;
      previewing = true;
      status.textContent = '正在生成试听…';
      update();
      try {
        const {audio} = await call(space, 'tuning_preview', {selection, tuning});
        if (mine !== ticket) return;
        if (!shown() || select.value !== selection) { status.textContent = ''; return; }
        const clip = sample = new Audio('data:audio/wav;base64,' + audio);
        const observer = new MutationObserver(() => { if (!shown()) clip.pause(); });
        observer.observe($('modal'), {attributes: true, attributeFilter: ['hidden']});
        observer.observe($('dialog'), {childList: true});
        const tab = section.closest('[data-set-tab]');
        if (tab) observer.observe(tab, {attributes: true, attributeFilter: ['hidden']});
        clip.onpause = clip.onended = () => { observer.disconnect(); update(); };
        try { await clip.play(); }
        catch {
          observer.disconnect();
          throw new Error('试听音频暂时无法播放，请重试。');
        }
        status.textContent = '';
      } catch (error) {
        if (mine === ticket) status.textContent = errorText(error);
      } finally {
        if (mine === ticket) {
          previewing = false;
          update();
        }
      }
    };
    save.onclick = async () => {
      if (locked) return;
      stop();
      saving = true;
      update();
      section.dispatchEvent(new Event('tuningsaving'));
      let ok = false;
      try {
        ({tuning: saved} = await call(space, 'tuning_set', {tuning: draft()}));
        status.textContent = '调音已保存。';
        ok = true;
      } catch (error) { status.textContent = errorText(error); }
      finally {
        saving = false;
        update();
        section.dispatchEvent(new CustomEvent('tuningsaved', {detail: {ok}}));
      }
    };
    return {pause: stop, lock(on) { locked = on; update(); }};
  }

  async function setup(panel, space) {
    const toggle = panel.querySelector('#voiceEnabled'), select = panel.querySelector('#voiceSelection');
    const status = panel.querySelector('#voiceComponents'), save = panel.querySelector('#voiceSave');
    const installHelp = panel.querySelector('#voiceInstallHelp');
    function update(data) {
      // The server lists the bundled voices, then this companion's cloned voice when there is one.
      select.replaceChildren(...Object.keys(data.voices).map(value => {
        const option = document.createElement('option');
        const name = value === 'clone' ? '克隆音色' : (value.startsWith('female') ? '女声 ' : '男声 ') + value.slice(-1);
        option.value = value;
        option.textContent = data.voices[value] ? name : name + '（未安装）';
        return option;
      }));
      toggle.checked = data.enabled;
      select.value = data.selection;
      status.textContent = data.sensevoice ? '本机录音识别可用。' : '本机录音识别未安装。';
      if (data.tts === false) status.textContent += ' 本机未安装 Qwen3-TTS，可以试听内置样音，暂不能合成语音回复。';
      if (installHelp) installHelp.hidden = !data.tts_setup;
      toggle.disabled = select.disabled = save.disabled = false;
    }
    try {
      const data = await call(space, 'config');
      update(data);
      const tuning = panel.querySelector('#voiceTuning');
      if (tuning && setupTuning(tuning, space, select, data)) tuning.hidden = false;
    } catch (error) { status.textContent = errorText(error); return; }
    save.onclick = async () => {
      save.disabled = true;
      try {
        update(await call(space, 'set', {enabled: toggle.checked, selection: select.value}));
        status.textContent = '语音设置已保存。';
      } catch (error) { status.textContent = errorText(error); }
      finally { save.disabled = false; }
    };
  }
  record.onclick = () => pending?.phase === 'recording' ? stop() : start();
  $('voiceCancel').onclick = () => cancel();
  addEventListener('pagehide', () => cancel(''));
  show(typeof S !== 'undefined' ? S?.space : undefined);
  return {show, setup, setupTuning};
})();
