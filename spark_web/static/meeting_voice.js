/* global api, asrBlob, asrFileName, asrMediaRecorder, currentMeeting, reviewDocument,
   reviewEditor, reviewBusy, reviewSelectedRange, reviewSelectionPoints, reviewSelection,
   reviewEditingCommentId, reviewStatus, showReviewCommentDialog, toast */
(() => {
  'use strict';

  const byId = id => document.getElementById(id);
  const post = (path, data, timeout=30000) => api(path, {
    method:'POST', body:JSON.stringify(data),
    ...(typeof AbortSignal.timeout === 'function' ? {signal:AbortSignal.timeout(timeout)} : {})
  });
  const voice = data => post('/api/voice', data, data.action === 'file' ? 150000 : 18000);
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const icon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 17v5M9 22h6"/></svg>';
  const histories = new Map(); // this page only, indexed by member/week/topic/round
  const pending = new Set();
  let capabilities, selectedEngine = '', opinion, comment, meeting, listening, lastBusy = false;

  function status() {
    if (!capabilities) capabilities = api('/api/voice').catch(() => {
      capabilities = null;
      return {live:false, file:false};
    });
    return capabilities;
  }
  function bytesToBase64(bytes) {
    let value = '';
    for (let i=0; i<bytes.length; i+=16384) value += String.fromCharCode(...bytes.subarray(i,i+16384));
    return btoa(value);
  }
  function correct(text, rules) {
    // Match a term once. A replacement must never trigger another correction.
    const words = Object.keys(rules || {}).filter(Boolean).sort((a,b) => b.length-a.length);
    if (!words.length) return text;
    const pattern = words.map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
    return text.replace(new RegExp(pattern,'gu'), (word, index) => {
      const joined = /\w/.test(word[0]) && /\w/.test(text[index-1] || '') ||
        /\w/.test(word.at(-1)) && /\w/.test(text[index+word.length] || '');
      return joined ? word : rules[word];
    });
  }
  function attached(panel) {
    if (!panel || !panel.box.isConnected) return false;
    if (panel.kind === 'comment') return comment === panel && byId('reviewCommentDialog').open &&
      reviewDocument?.id === panel.id && reviewDocument?.revision === panel.revision;
    return opinion === panel && !panel.value.closed;
  }
  function eligible(panel) {
    if (!attached(panel) || panel.editor.disabled || !panel.editor.getClientRects().length) return false;
    if (panel.kind === 'comment') return true;
    if (byId('reviewCommentDialog').open) return false;
    if (!meeting?.active) return true;
    return !meeting.stale && meeting.phase === 'discussion' && String(meeting.current?.topic_id) === panel.topicId &&
      panel.week === meeting.week && panel.value.username === meeting.member &&
      Number(meeting.current?.number) === Number(panel.value.number);
  }
  function isPending(panel) {
    return Array.from(pending).some(part => part.panel.key === panel.key);
  }
  function busyChanged() {
    if (lastBusy !== Boolean(pending.size)) {
      lastBusy = Boolean(pending.size);
      window.SparkMeeting?.busyChanged();
    }
  }
  function complete(part) {
    pending.delete(part);
    const panel = currentPanel(part.panel);
    if (panel.waiting && !isPending(panel)) {
      panel.waiting = false;
      panel.message('录入结束，请核对后再提交。');
    }
    busyChanged();
  }
  function currentPanel(source) {
    return source.kind === 'opinion' && opinion?.key === source.key ? opinion : source;
  }
  function append(editor, text) {
    const next = (editor.value ? editor.value + '\n' : '') + text;
    if (editor.maxLength > 0 && next.length > editor.maxLength) return false;
    editor.value = next;
    editor.dispatchEvent(new Event('input', {bubbles:true}));
    editor.scrollTop = editor.scrollHeight;
    return true;
  }
  function deliver(source, raw, verified=true) {
    const text = raw?.trim();
    if (!text) return;
    const panel = currentPanel(source);
    const history = source.history;
    history.lines.push((verified ? '' : '〔未定稿〕') + text);
    panel.showHistory();
    if (!verified) {
      panel.waiting = false;
      panel.message('最后一句未确认，请展开「原话」核对。', true);
      return;
    }
    // A detached editor still stages under its original key in app.js.
    // Never borrow the currently focused field, even after a host jump.
    if (panel.kind === 'comment' && !attached(panel)) return;
    if ((panel.kind === 'opinion' && panel.section.voiceKey !== panel.key) ||
        panel.editor.disabled || !append(panel.editor, correct(text, source.corrections))) {
      history.blocked = true;
      panel.waiting = false;
      panel.message('未能追加文字，请展开「原话」复制并核对。', true);
    }
  }
  function preview(source, text) {
    const panel = currentPanel(source);
    const el = panel.find('preview');
    const previous = panel.interim || '';
    let common = 0;
    while (common < previous.length && previous[common] === text[common]) common++;
    if (common && /[\uD800-\uDBFF]/.test(text[common-1])) common--;
    panel.interim = text;
    el.firstElementChild.textContent = text.slice(0,common);
    el.lastElementChild.textContent = text.slice(common);
    el.hidden = !text;
    el.scrollTop = el.scrollHeight;
  }

  // One authenticated stream per utterance, with a local silence gate. The
  // immutable panel is captured at speech onset, not at the network response.
  class Utterance {
    constructor(panel, owner, firstFrames) {
      this.panel = panel;
      this.owner = owner;
      this.frames = firstFrames;
      this.ack = 0;
      this.seq = 0;
      this.tail = '';
      this.quiet = 0;
      this.done = false;
      this.ending = false;
      // Reopening after silence can race a late final. Keep this panel's
      // utterances ordered even if the next one is ready before its predecessor.
      this.previous = panel.history.finished;
      panel.history.finished = new Promise(resolve=>{ this.unlock = resolve; });
      pending.add(this);
      busyChanged();
      this.pump();
    }
    push(frame, speech) {
      if (this.done || this.ending) return;
      this.frames.push(frame);
      this.quiet = speech ? 0 : this.quiet + 1;
      if (this.frames.length > 300) {
        this.fail('网络积压超过 12 秒，已停止录入。请检查「原话」并重试。');
        return;
      }
      if (this.quiet >= 95 || (this.quiet >= 35 && this.ack && !this.tail)) this.finish();
      else if (this.frames.length >= 9) this.pump();
    }
    finish() {
      this.ending = true;
      if (this.owner.part === this) this.owner.part = null;
      this.pump();
    }
    read(result) {
      if (this.done) return;
      for (const item of result.finals || []) {
        if (item.id <= this.ack) continue;
        deliver(this.panel, item.text);
        this.ack = item.id;
        this.tail = '';
      }
      this.tail = result.interim || (result.closed ? this.tail : '');
      preview(this.panel, this.tail);
      if (result.error) throw new Error(result.error);
      if (result.rotate) this.finish();
      if (result.closed && !this.ending) throw new Error('实时转写已断开，请确认最后一句并重试。');
    }
    async pump() {
      if (this.sending || this.done) return;
      this.sending = true;
      try {
        if (!this.stream) {
          await this.previous;
          if (this.done) return;
          const result = await voice({action:'start', topic_id:this.panel.topicId});
          this.stream = result.stream_id;
          if (!this.stream) throw new Error(result.error || '未能建立语音连接。');
          if (this.done) {
            voice({action:'finish', stream_id:this.stream, ack:0}).catch(()=>{});
            return;
          }
        }
        while (!this.done && (this.frames.length >= 9 || (this.ending && this.frames.length))) {
          const frames = this.frames.splice(0,45);
          const samples = new Int16Array(frames.length * 640);
          frames.forEach((frame,i) => samples.set(frame, i*640));
          const payload = {action:'chunk', stream_id:this.stream, seq:this.seq, ack:this.ack,
            audio:bytesToBase64(new Uint8Array(samples.buffer))};
          let result;
          try {
            result = await voice(payload);
          } catch (error) {
            // Sequence numbers make a lost HTTP response safe to retry once.
            if (this.done || error.status && error.status < 500) throw error;
            result = await voice(payload);
          }
          this.seq++;
          this.read(result);
        }
        if (this.ending && !this.done) {
          this.read(await voice({action:'finish', stream_id:this.stream, ack:this.ack}));
          this.release();
        }
      } catch (error) {
        this.fail(error.message);
      } finally {
        this.sending = false;
      }
    }
    fail(reason) {
      if (this.done) return;
      if (this.stream) voice({action:'finish', stream_id:this.stream, ack:this.ack}).catch(()=>{});
      this.release();
      if (listening === this.owner) stop();
      currentPanel(this.panel).message('转写中断 · '+reason+' 可重新开启或切换听写方式。',true);
    }
    release() {
      this.done = true;
      this.unlock();
      this.frames.length = 0;
      if (this.owner.part === this) this.owner.part = null;
      if (this.tail) deliver(this.panel,this.tail,false);
      preview(this.panel,'');
      complete(this);
    }
  }

  async function startMic(owner) {
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext || !window.AudioWorkletNode)
      throw new Error('当前环境不支持实时麦克风。请使用 HTTPS 页面或切换至系统听写。');
    const context = owner.ctx = new AudioContext({sampleRate:16000});
    await context.resume();
    if (listening !== owner) return;
    await context.audioWorklet.addModule('/static/meeting_voice_worklet.js');
    if (listening !== owner) return;
    const stream = await navigator.mediaDevices.getUserMedia({audio:{
      channelCount:1, echoCancellation:true, noiseSuppression:true, autoGainControl:true
    }});
    if (listening !== owner) {
      stream.getTracks().forEach(track => track.stop());
      return;
    }
    owner.stream = stream;
    const node = owner.node = new AudioWorkletNode(context,'spark-meeting-microphone');
    const input = context.createMediaStreamSource(stream);
    input.connect(node);
    node.connect(context.destination);
    stream.getAudioTracks()[0].onended = () => failMic(owner,'麦克风已断开，请检查设备。');
    node.onprocessorerror = () => failMic(owner,'采集异常，请检查麦克风后重试。');
    node.port.onmessage = event => {
      const panel = owner.panel;
      if (listening !== owner || !eligible(panel)) return;
      const frame = event.data;
      let total = 0;
      for (const sample of frame) total += sample * sample;
      const rms = Math.sqrt(total / frame.length) / 32768;
      panel.find('level').value = Math.min(1,rms*8);
      const speech = rms > .008;
      if (owner.part) owner.part.push(frame,speech);
      else {
        owner.lead.push(frame);
        if (owner.lead.length > 7) owner.lead.shift();
        if (speech) owner.part = new Utterance(panel,owner,owner.lead.splice(0));
      }
    };
    owner.ready = true;
    owner.panel?.render();
  }

  // Web Speech has its own audio capture and may use the browser vendor's
  // cloud. Never activate it as a silent fallback after another engine fails.
  function startBrowser(owner) {
    if (owner.recognizer || !eligible(owner.panel) || listening !== owner) return;
    const panel = owner.panel;
    const recognizer = owner.recognizer = new Recognition();
    const part = {panel};
    let interim = '', started = false;
    const update = active => {
      if (active) { pending.add(part); busyChanged(); }
      else complete(part);
      panel.find('level').value = active ? .8 : 0;
    };
    recognizer.lang = 'zh-CN';
    recognizer.interimResults = true;
    recognizer.continuous = true;
    recognizer.onstart = () => {
      if (listening !== owner || owner.panel !== panel) { recognizer.stop(); return; }
      started = owner.ready = true;
      panel.render();
    };
    recognizer.onspeechstart = () => update(true);
    recognizer.onresult = event => {
      interim = '';
      for (let i=0; i<event.results.length; i++) {
        const result = event.results[i];
        if (result.isFinal) deliver(panel,result[0].transcript);
        else interim += result[0].transcript;
      }
      update(Boolean(interim));
      preview(panel,interim);
    };
    recognizer.onerror = event => {
      if (event.error === 'no-speech' || event.error === 'aborted') return;
      const message = {'not-allowed':'请允许麦克风权限。','audio-capture':'无法使用麦克风。',
        network:'浏览器语音服务连接失败，可尝试 Win + H。','service-not-allowed':'当前浏览器不支持此听写服务。'};
      failMic(owner,message[event.error] || '浏览器听写失败 · '+event.error);
    };
    recognizer.onend = () => {
      if (interim) deliver(panel,interim,false);
      preview(panel,'');
      update(false);
      owner.recognizer = null;
      if (listening !== owner) return;
      if (!started && owner.panel === panel) return failMic(owner,'浏览器未能开启听写，请检查权限。');
      setTimeout(() => {
        try { startBrowser(owner); }
        catch (error) { failMic(owner,error.message); }
      },250);
    };
    recognizer.start();
  }
  function failMic(owner, reason) {
    if (listening !== owner) return;
    const panel = owner.panel;
    stop();
    panel?.message(reason,true);
  }
  function detach(owner) {
    owner.part?.finish();
    owner.lead.length = 0;
    try { owner.recognizer?.stop(); } catch {}
    const previous = owner.panel;
    owner.panel = null;
    previous?.render();
  }
  function stop() {
    const owner = listening;
    if (!owner) return;
    listening = null;
    clearInterval(owner.watch);
    detach(owner);
    owner.stream?.getTracks().forEach(track => track.stop());
    owner.node?.disconnect();
    owner.ctx?.close().catch(()=>{});
  }
  function synchronize() {
    const owner = listening;
    if (!owner) return;
    const next = owner.kind === 'opinion' ? opinion : comment;
    if (owner.sessionId !== meeting?.session_id) return stop();
    if (owner.panel === next && eligible(next)) return;
    if (owner.panel) {
      detach(owner);
      owner.detachedAt = Date.now();
    }
    if (!eligible(next)) {
      if (Date.now()-owner.detachedAt > 5000 || owner.kind === 'comment') stop();
      return;
    }
    // No automatic transfer to another account or a new meeting.
    if (owner.member !== next.value.username) return stop();
    owner.panel = next;
    if (owner.engine === 'browser') {
      try { startBrowser(owner); }
      catch (error) { return failMic(owner,error.message); }
    }
    next.vocabulary();
    next.render();
  }
  async function begin(panel, approved=false) {
    if (!eligible(panel)) return panel.message('请等待当前项目加载完成。',true);
    const engine = panel.engine.value;
    if (engine === 'keyboard') return panel.focusKeyboard();
    const where = panel.kind === 'opinion' ? '连续转写到当前项目的个人意见，切换卡片时自动跟随。' :
      '仅录入本条批注，关闭批注窗口即停止。';
    const destination = engine === 'gemini' ?
      '将通过工作台把本人的麦克风语音及项目术语发送给 Google Gemini，可能消耗额度或产生费用。' :
      '浏览器听写可能将本人的麦克风语音发送到浏览器厂商的在线服务。';
    if (!approved) {
      // A background workbench may have its native dialogs suppressed when
      // the user is reviewing Talk in another tab. Keep consent in the card.
      panel.confirmUse(destination+where+'不会自动提交。请先获得参会人同意。','同意并开启',()=>begin(panel,true));
      return;
    }
    panel.find('consent').hidden = true;
    stop();
    panel.paused = false;
    const owner = listening = {
      panel,engine,kind:panel.kind,member:panel.value.username,sessionId:meeting?.session_id,
      lead:[],detachedAt:Date.now()
    };
    owner.watch = setInterval(synchronize,200);
    panel.message('');
    panel.render();
    panel.vocabulary();
    try {
      if (engine === 'gemini') await startMic(owner);
      else startBrowser(owner);
    } catch (error) {
      failMic(owner,error.name === 'NotAllowedError' ? '请允许麦克风权限后重试。' : '无法开启麦克风 · '+error.message);
    }
  }
  function guardSubmit(panel,event) {
    if (!attached(panel) || !isPending(panel)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (listening?.panel === panel) {
      panel.paused = true;
      stop();
    }
    panel.waiting = isPending(panel);
    panel.message(panel.waiting ? '正在收尾，请等待最后一句后再提交。' : '请核对最后一句后再提交。',true);
  }


  class Panel {
    constructor(data) {
      Object.assign(this,data);
      this.topicId = String(data.topicId);
      const box = this.box = document.createElement('div');
      box.className = 'spark-voice';
      box.innerHTML = `
        <div class="sv-row">
          <button class="sv-mic" type="button">${icon}<span>语音输入</span></button>
          <button class="sv-stop" type="button" hidden>停止</button>
          <progress class="sv-level" aria-label="麦克风活动" max="1" value="0" hidden></progress>
          <button class="sv-polish" type="button">整理意见</button>
          <button class="sv-toggle sv-subtle" type="button" aria-expanded="false">语音设置</button>
          <button class="sv-history sv-subtle" type="button" aria-expanded="false" hidden></button>
        </div>
        <div class="sv-status" role="status"></div>
        <div class="sv-box sv-consent" hidden>
          <p></p>
          <div class="sv-row">
            <button class="sv-begin primary" type="button">同意并开启</button>
            <button class="sv-cancel" type="button">取消</button>
          </div>
        </div>
        <div class="sv-preview" hidden><span></span><em></em></div>
        <div class="sv-box sv-settings" hidden>
          <label>输入方式<select class="sv-engine">
            <option value="gemini">Gemini 实时转写</option>
            <option value="browser">浏览器听写</option>
            <option value="keyboard">系统听写 · Win + H</option>
          </select></label>
          <p class="sv-reason"></p>
          <details class="sv-key-help" hidden>
            <summary>如何配置 Gemini 转写？</summary>
            <p>请管理员在 <a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener noreferrer">Google AI Studio</a> 创建 API 密钥。实时和录音转写共用一个密钥。</p>
            <p>在 Railway 工作台服务的 Variables 中添加 <code>SPARK_GEMINI_TRANSCRIBE_KEY</code>，部署后刷新页面。本地版请写入 .env 并重启。请勿把密钥贴进意见或批注。</p>
            <p>音频和术语会发送给 Google。请先核对<a href="https://aistudio.google.com/rate-limit" target="_blank" rel="noopener noreferrer">项目额度</a>和<a href="https://ai.google.dev/gemini-api/terms" target="_blank" rel="noopener noreferrer">数据使用条款</a>。免费服务请勿上传个人信息或保密内容。</p>
          </details>
          <p>只用本人的麦克风，请戴耳机以免录入其他人。Windows 也可点击输入框，按 Win + H 听写。</p>
          <details>
            <summary class="sv-count">当前项目术语</summary>
            <p>Gemini 参考热词，个人纠错只影响此项目后续语音。数字和表决需自己核对。</p>
            <div class="sv-terms"></div>
            <div class="sv-row">
              <label>错词<input class="sv-from" maxlength="48" placeholder="识别结果"></label>
              <label>正确写法<input class="sv-to" maxlength="48" placeholder="标准写法"></label>
              <button class="sv-learn" type="button">记住</button>
            </div>
            <div class="sv-personal"></div>
          </details>
        </div>
        <div class="sv-box sv-historybox" hidden>
          <strong>本页转写原话 · 刷新后清除</strong>
          <div class="sv-original"></div>
        </div>
        <div class="sv-box sv-result" hidden>
          <strong>整理预览 · 请核对数字、条件和否定词</strong>
          <textarea class="sv-edited" rows="3" aria-label="整理后的个人意见"></textarea>
          <div class="sv-row">
            <button class="sv-accept primary" type="button">采用整理结果</button>
            <button class="sv-dismiss" type="button">保留原文</button>
          </div>
        </div>`;
      this.history = histories.get(this.key) || {lines:[]};
      if (this.kind === 'opinion') histories.set(this.key,this.history);
      this.editor.closest('label').before(box);
      this.engine = this.find('engine');
      this.engine.onchange = () => {
        this.paused = false;
        this.find('consent').hidden = true;
        selectedEngine = this.engine.value;
        this.render();
      };
      this.find('cancel').onclick = () => { this.find('consent').hidden = true; };
      const mic = this.find('mic');
      mic.disabled = true;
      mic.onclick = () => {
        if (listening?.panel === this) {
          this.paused = true;
          stop();
        } else begin(this,this.paused);
      };
      this.find('stop').onclick = () => {
        this.paused = false;
        stop();
        this.render();
      };
      this.find('toggle').onclick = () => {
        if (this.toggle('toggle','settings')) this.vocabulary();
      };
      this.find('history').onclick = () => this.toggle('history','historybox');
      this.find('polish').hidden = this.kind !== 'opinion';
      this.find('polish').onclick = () => this.polish();
      this.find('learn').onclick = () => {
        if (!this.find('to').value.trim()) return this.message('请填写正确写法。',true);
        this.saveWord(this.find('from').value,this.find('to').value);
      };
      for (const field of ['from','to']) {
        this.find(field).onkeydown = event => {
          if (event.key === 'Enter' && !event.isComposing) {
            event.preventDefault();
            this.find('learn').click();
          }
        };
      }
      this.find('dismiss').onclick = () => { this.find('result').hidden = true; };
      this.find('accept').onclick = () => {
        if (!eligible(this) || this.editor.value !== this.original || isPending(this))
          return this.message('内容已变化，请重新整理。',true);
        const revised = this.find('edited').value.trim();
        if (!revised || revised.length > this.editor.maxLength) return this.message('请核对意见长度。',true);
        this.editor.value = revised;
        this.editor.dispatchEvent(new Event('input',{bubbles:true}));
        this.find('result').hidden = true;
        this.message('已填入个人意见，请核对后提交。');
      };
      this.showHistory();
      if (this.history.blocked) this.message('有未能追加的内容，请核对「原话」。',true);
      this.initialized = status().then(config => {
        this.find('key-help').hidden = !(config.provider === 'gemini' && config.file === false);
        const available = new Set(['keyboard']);
        if (Recognition) available.add('browser');
        if (config.live && navigator.mediaDevices?.getUserMedia && window.AudioWorkletNode) available.add('gemini');
        for (const option of this.engine.options) option.disabled = !available.has(option.value);
        this.engine.value = available.has(selectedEngine) ? selectedEngine :
          available.has('gemini') ? 'gemini' : available.has('browser') ? 'browser' : 'keyboard';
        this.find('reason').textContent = available.has('gemini') ?
          'Gemini 按发言连接，静音后自动断流。可能产生费用。' :
          (config.reason || '当前无法使用 Gemini 实时转写')+'。浏览器和系统听写可能联网。';
        mic.disabled = false;
        this.render();
      });
    }
    find(name) { return this.box.querySelector('.sv-'+name); }
    confirmUse(text, label, run) {
      const notice = this.find('consent'), confirmButton = this.find('begin');
      notice.querySelector('p').textContent = text;
      confirmButton.textContent = label;
      confirmButton.onclick = () => {notice.hidden = true; run();};
      notice.hidden = false;
      notice.scrollIntoView({block:'nearest'});
    }
    toggle(button, area) {
      const box = this.find(area);
      box.hidden = !box.hidden;
      this.find(button).setAttribute('aria-expanded',String(!box.hidden));
      return !box.hidden;
    }
    message(text,warn=false) {
      this.notice = text;
      this.warning = warn;
      this.render();
    }
    focusKeyboard() {
      this.editor.focus();
      this.message('已聚焦输入框，按 Win + H 或使用系统听写。');
    }
    render() {
      const active = listening?.panel === this;
      const keyboard = this.engine.value === 'keyboard';
      this.box.dataset.state = active ? 'on' : 'off';
      this.engine.disabled = active;
      this.find('mic').querySelector('span').textContent = active ? '暂停' : this.paused ? '继续' :
        keyboard ? '系统听写' : '语音输入';
      this.find('stop').hidden = !active && !this.paused;
      this.find('level').hidden = !active;
      const source = this.engine.value === 'gemini' ? 'Gemini' : '浏览器';
      const label = this.find('status');
      label.dataset.warn = String(Boolean(this.warning));
      const capture = active ? (listening.ready ? '正在聆听' : '正在连接')+' · '+source+' · '+
        (this.kind === 'opinion' ? '#'+this.topicId : '本条批注') : this.paused ? '麦克风已暂停' : '';
      label.textContent = [capture,this.notice].filter(Boolean).join('　');
      label.hidden = !label.textContent;
    }
    showHistory() {
      const button = this.find('history');
      button.hidden = !this.history.lines.length;
      button.textContent = '原话 '+this.history.lines.length;
      this.find('original').textContent = this.history.lines.join('\n');
    }
    vocabulary() {
      if (!this.vocabPromise && /^\d+$/.test(this.topicId)) {
        this.vocabPromise = api('/api/voice/vocabulary?topic_id='+encodeURIComponent(this.topicId))
          .then(value => this.showTerms(value))
          .catch(() => {
            this.vocabPromise = null;
            this.find('count').textContent = '暂时无法加载术语，请重新打开设置重试。';
          });
      }
      return this.vocabPromise;
    }
    showTerms(data) {
      this.corrections = data.corrections || {};
      const terms = data.terms || [];
      this.find('count').textContent = '项目与生态热词 · '+terms.length+' 个';
      this.find('terms').textContent = terms.join('　');
      const list = this.find('personal');
      list.replaceChildren();
      for (const [word,replacement] of Object.entries(data.personal || {})) {
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'sv-subtle';
        remove.textContent = '移除';
        remove.onclick = () => this.saveWord(word,'');
        const line = document.createElement('div');
        line.append(word+' → '+replacement+' ',remove);
        list.append(line);
      }
    }
    async saveWord(from,to) {
      const button = this.find('learn');
      if (button.disabled) return;
      if (!from.trim()) return this.message('请填写错词。',true);
      button.disabled = true;
      try {
        await this.vocabPromise;
        const data = await post('/api/voice/vocabulary',{topic_id:this.topicId,correction:{from,to}});
        this.showTerms(data);
        this.find('from').value = this.find('to').value = '';
        this.message(to ? '已记住此项目的个人纠错。' : '已移除此条纠错。');
      } catch (error) { this.message(error.message,true); }
      finally { button.disabled = false; }
    }
    async polish(approved=false) {
      if (!this.editor.value.trim()) return this.message('请先输入具体意见。',true);
      if (isPending(this) || !eligible(this)) return this.message('请等最后一句转写完成再整理。',true);
      if (!approved) return this.confirmUse('将当前个人意见及相关术语发给工作台配置的 AI，可能产生费用。整理结果由你核对后采用。',
        '确认整理',()=>this.polish(true));
      this.original = this.editor.value;
      const button = this.find('polish');
      button.disabled = true;
      button.textContent = '整理中…';
      this.find('result').hidden = true;
      try {
        const data = await post('/api/voice/polish',
          {topic_id:this.topicId,week:this.week,text:this.original},75000);
        this.find('edited').value = data.text;
        this.find('result').hidden = false;
        this.message('');
      } catch (error) { this.message(error.message,true); }
      finally { button.disabled = false; button.textContent = '整理意见'; }
    }
  }


  function attachOpinion(data) {
    if (!data.section.isConnected) return;
    if (data.section.voiceKey === data.key && !data.value.closed) return;
    data.section.querySelector('.spark-voice')?.remove();
    data.section.voiceKey = data.key;
    opinion = data.value.closed ? null : new Panel({...data,kind:'opinion'});
    if (opinion) {
      const panel = opinion;
      data.section.querySelector('.mi-save-opinion').addEventListener('click', e=>guardSubmit(panel,e),true);
    }
    // app.js finishes enabling the loaded editor immediately after this hook.
    // A microtask also avoids waiting for background-tab interval throttling.
    queueMicrotask(synchronize);
  }

  // Reuse the exact quote offsets, edit checks and explicit save path of the
  // existing comment dialog. A transcript cannot submit or adopt a comment.
  const dialog = byId('reviewCommentDialog');
  const editor = byId('reviewCommentText');
  let autoStart = false;
  function attachComment() {
    if (dialog.open && reviewDocument) {
      stop();
      comment?.box.remove();
      comment = new Panel({kind:'comment',editor,id:reviewDocument.id,revision:reviewDocument.revision,
        topicId:reviewDocument.topic_id,key:Symbol('comment'),value:{}});
      if (autoStart) {
        const panel = comment;
        panel.initialized.then(() => { if (attached(panel)) begin(panel); });
      }
    } else {
      if (listening?.kind === 'comment') stop();
      comment?.box.remove();
      comment = null;
    }
    autoStart = false;
  }
  function voiceComment(range) {
    if (!reviewDocument || reviewBusy || reviewEditor().readOnly || dialog.open) return;
    const text = reviewEditor().value;
    let [start,end] = range || reviewSelectedRange();
    const all = start === end;
    if (all) {start=0; end=text.length;}
    const selected = reviewSelectionPoints(text,start,end);
    if (!selected.quote.trim()) return reviewStatus('暂无可批注的正文。');
    if (selected.end-selected.start > 100000) return reviewStatus('请选中不超过 100,000 字符的正文。');
    reviewEditingCommentId = null;
    reviewSelection = {start:selected.start,end:selected.end};
    byId('reviewCommentTitle').textContent = '语音批注 · '+(all ? '全文' : range ? '本段' : '选中内容');
    byId('reviewCommentQuote').textContent = selected.quote;
    editor.value = '';
    autoStart = true;
    showReviewCommentDialog('rewrite');
  }
  function installComments() {
    const button = document.createElement('button');
    button.type = 'button';
    button.id = 'sv-review';
    button.innerHTML = icon+'语音批注';
    button.title = '选中正文后批注该范围，未选中时批注全文';
    button.onpointerdown = event => event.preventDefault();
    button.onclick = () => voiceComment();
    byId('reviewCommentAdd').after(button);
    const update = () => {
      button.hidden = reviewEditor().readOnly || reviewEditor().disabled;
      for (const paragraph of byId('reviewBasisContent').querySelectorAll('.review-paragraph')) {
        const side = paragraph.parentElement.querySelector('.review-basis-side');
        if (!side) continue;
        const prior = side.querySelector('.sv-paragraph');
        if (prior) {
          prior.hidden = button.hidden;
          continue;
        }
        const mic = document.createElement('button');
        mic.type = 'button';
        mic.hidden = button.hidden;
        mic.className = 'sv-paragraph';
        mic.innerHTML = icon+'批注本段';
        mic.onclick = () => voiceComment([Number(paragraph.dataset.start),Number(paragraph.dataset.end)]);
        side.append(mic);
      }
    };
    new MutationObserver(update).observe(reviewEditor(),{attributes:true,attributeFilter:['readonly','disabled']});
    new MutationObserver(update).observe(byId('reviewBasisContent'),{childList:true});
    new MutationObserver(attachComment).observe(dialog,{attributes:true,attributeFilter:['open']});
    byId('reviewCommentForm').addEventListener('submit',e=>guardSubmit(comment,e),true);
    update();
  }

  function installFileTranscription() {
    const local = byId('asrTranscribeBtn');
    const panel = local.closest('.asr-panel');
    panel.querySelector('h2').textContent = '录音转写';
    const button = document.createElement('button');
    button.type = 'button';
    button.id = 'sv-file';
    button.textContent = 'Gemini 转写';
    button.title = '将音频发送至 Google Gemini · 最大 8 MB';
    local.after(button);
    const note = document.createElement('p');
    note.className = 'muted';
    note.textContent = '「转写」使用工作台本地模型。「Gemini 转写」将音频和热词发送至 Google，不含说话人分离，可能产生费用。';
    panel.querySelector('.toolbar').after(note);
    const recovered = document.createElement('textarea');
    recovered.readOnly = recovered.hidden = true;
    recovered.setAttribute('aria-label','其他会议的转写结果，请手动复制');
    note.after(recovered);
    button.onclick = async () => {
      const audio = asrBlob, name = asrFileName, id = currentMeeting;
      if (!id) return toast('请先选择会议。',true);
      if (asrMediaRecorder?.state === 'recording') return toast('请先停止录音。',true);
      if (!audio?.size) return toast('请先录音或选择音频文件。',true);
      const vocabulary = byId('asrGlossary').value.split(/\n/).map(term=>term.trim()).filter(Boolean);
      if (vocabulary.length > 100) return toast('Gemini 额外热词最多 100 个，请精简后重试。',true);
      button.disabled = true;
      try {
        const config = await status();
        if (!config.file) return toast(config.reason || '未启用 Gemini 转写，请选择其他转写方式。',true);
        if (audio.size > config.max_file_bytes) return toast('Gemini 音频上限 8 MB，请分段或使用本地转写。',true);
        if (id !== currentMeeting || audio !== asrBlob) return;
        if (!confirm('将「'+name+'」和热词发送至 Google Gemini 转写，可能产生费用。已取得参会人同意并继续？')) return;
        button.textContent = '转写中…';
        const mime = audio.type || 'audio/'+(name.split('.').pop() || 'webm').toLowerCase();
        const result = await voice({action:'file',mime_type:mime.replace(/^video\/webm/,'audio/webm'),
          vocabulary,audio:bytesToBase64(new Uint8Array(await audio.arrayBuffer()))});
        if (id !== currentMeeting) {
          recovered.hidden = false;
          recovered.value += '〔'+name+'〕\n'+result.text+'\n';
          return toast('已切换会议，结果保留在录音转写区，请复制到原会议。',true);
        }
        append(byId('meetingTranscript'),result.text);
        toast('已追加到转写文本，核对后请保存会议。');
      } catch (error) { toast(error.message,true); }
      finally { button.disabled = false; button.textContent = 'Gemini 转写'; }
    };
  }

  window.SparkVoice = {
    attachOpinion, stop, busy:()=>Boolean(pending.size),
    session(value) { meeting = value; synchronize(); }
  };
  installComments();
  installFileTranscription();
  window.addEventListener('pagehide',stop);
  byId('logout').addEventListener('click',stop,true);
})();
