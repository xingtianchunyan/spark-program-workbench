/* global api */
// Packaged with the MV3 panel. The workbench owns credentials, ASR and terms.
// The panel records only after explicit consent, with no microphone in the worker.
(() => {
  'use strict';

  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const voice = body => api('voice', body);
  const permissionPage = () => window.chrome?.runtime?.getURL?.('microphone.html');
  const micProblems = {
    NotAllowedError:'扩展未获得麦克风权限。请先在独立页面授权。',
    SecurityError:'Chrome 或系统策略限制了麦克风，请检查权限。',
    NotFoundError:'未找到麦克风，请连接设备并检查默认输入。',
    NotReadableError:'麦克风无法读取，请检查设备是否被占用。',
    AbortError:'麦克风启动中断，请检查设备后重试。'
  };
  let active, listening, resume, member, generation = 0, selected = '';
  const histories = new Map();  // Memory only. Never persist voice or opinions to chrome.storage.

  function eligible(card) {
    return active === card && card.generation === generation && !document.hidden &&
      card.editor.isConnected && card.box.isConnected && !card.editor.disabled && !card.editor.readOnly;
  }

  function busy() {
    return Boolean(active && (active.pending.size || active.polishing || active.stopping));
  }

  function pending(card, item, value) {
    if (value) card.pending.add(item);
    else card.pending.delete(item);
    if (card === active) {
      card.draw();
      card.onBusy?.();
    }
  }

  function bytesToBase64(bytes) {
    let value = '';
    for (let i=0; i<bytes.length; i+=16384) value += String.fromCharCode(...bytes.subarray(i,i+16384));
    return btoa(value);
  }
  function correct(text, rules) {
    // Same single-pass corrections as the workbench. No decision inference.
    const words = Object.keys(rules || {}).filter(Boolean).sort((a,b) => b.length-a.length);
    if (!words.length) return text;
    const pattern = words.map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
    return text.replace(new RegExp(pattern,'gu'), (word, index) => {
      const joined = /\w/.test(word[0]) && /\w/.test(text[index-1] || '') ||
        /\w/.test(word.at(-1)) && /\w/.test(text[index+word.length] || '');
      return joined ? word : rules[word];
    });
  }

  function replace(card, text) {
    if (!eligible(card) || card.editor.maxLength > 0 && text.length > card.editor.maxLength) return false;
    card.editor.value = text;
    card.editor.dispatchEvent(new Event('input', {bubbles:true}));
    card.editor.scrollTop = card.editor.scrollHeight;
    return true;
  }

  function deliver(card, raw, verified = true) {
    const text = raw?.trim();
    if (!text || card.generation !== generation) return;
    const target = active?.key === card.key ? active : null;
    const prefix = card.editor.value ? card.editor.value + '\n' : '';
    const added = verified && target === card && replace(card, prefix + correct(text, card.corrections));
    const history = card.history;
    const line = (added ? '' : verified ? '〔待核对〕' : '〔未定稿〕') + text;
    history.lines.push(line);
    if (!added) {
      history.unwritten = true;
      // Only the original card's archive may receive a late or interim result.
      // The host may already be several projects ahead of this utterance.
      if (card.generation === generation && card.member === member) card.onUnwritten?.(line);
    }
    target?.showHistory();
    if (!added) target?.message('有语音未写入意见，请展开原话核对。', true);
  }

  function preview(card, text) {
    if (card !== active) return;
    card.preview.hidden = !text;
    card.preview.textContent = text;
    card.preview.scrollTop = card.preview.scrollHeight;
  }

  // One connection per utterance, sequenced with the same 16 kHz / 40 ms protocol
  // as meeting_voice.js. Capture an immutable card before any network request.
  class Utterance {
    constructor(owner) {
      this.owner = owner;
      this.card = owner.card;
      this.frames = owner.lead.splice(0);
      this.ack = this.seq = this.quiet = 0;
      this.tail = '';
      this.previous = this.card.history.finished;
      this.finished = this.card.history.finished = new Promise(resolve => { this.unlock = resolve; });
      inflight.add(this);
      pending(this.card, this, true);
      this.pump();
    }
    push(frame, speech) {
      if (this.done || this.ending) return;
      this.frames.push(frame);
      this.quiet = speech ? 0 : this.quiet + 1;
      if (this.frames.length > 300) return this.fail('网络积压超过 12 秒，已停止录入。');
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
        if (this.owner.test) {
          if (active === this.card) {
            this.card.sample.hidden = false;
            this.card.sample.textContent += (this.card.sample.textContent ? '\n' : '') + item.text;
          }
        } else deliver(this.card, item.text);
        this.ack = item.id;
        this.tail = '';
      }
      this.tail = result.interim || (result.closed ? this.tail : '');
      preview(this.card, this.tail);
      if (result.error) throw Error(result.error);
      if (result.rotate) this.finish();
      if (result.closed && !this.ending) throw Error('实时转写已断开，请确认最后一句。');
    }
    async pump() {
      if (this.sending || this.done) return;
      this.sending = true;
      try {
        if (!this.stream) {
          await this.previous;
          if (this.done) return;
          const result = await voice({action:'start', topic_id:this.card.topic});
          if (this.done) return;
          this.stream = result.stream_id;
          if (!this.stream) throw Error('未能建立语音连接。');
        }
        while (!this.done && (this.frames.length >= 9 || (this.ending && this.frames.length))) {
          const frames = this.frames.splice(0,45);
          const samples = new Int16Array(frames.length * 640);
          frames.forEach((frame,i) => samples.set(frame,i*640));
          const payload = {action:'chunk', stream_id:this.stream, seq:this.seq, ack:this.ack,
            audio:bytesToBase64(new Uint8Array(samples.buffer))};
          let result;
          try { result = await voice(payload); }
          catch (error) {
            // One network retry; the same sequence number prevents duplicate audio.
            if (this.done || error.signedOut || !['TypeError','TimeoutError'].includes(error.name)) throw error;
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
      if (this.stream && !this.ending) {
        voice({action:'finish',stream_id:this.stream,ack:this.ack}).catch(()=>{});
      }
      const incomplete = Boolean(this.tail);
      this.release();
      failMic(this.owner, 'Gemini 转写失败 · ' + reason, incomplete);
    }
    release() {
      if (this.done) return;
      this.done = true;
      inflight.delete(this);
      this.unlock();
      this.frames.length = 0;
      if (this.owner.part === this) this.owner.part = null;
      if (this.tail && !this.owner.test) deliver(this.card,this.tail,false);
      preview(this.card,'');
      pending(this.card,this,false);
    }
  }

  async function startGemini(owner) {
    owner.step = 'audio';
    const ctx = owner.ctx = new AudioContext({sampleRate:16000});
    await ctx.resume();
    if (listening !== owner) return;
    await ctx.audioWorklet.addModule('voice-worklet.js');
    if (listening !== owner) return;
    owner.step = 'microphone';
    const stream = await navigator.mediaDevices.getUserMedia({audio:{
      channelCount:1, echoCancellation:true, noiseSuppression:true, autoGainControl:true
    }});
    if (listening !== owner) {
      stream.getTracks().forEach(track => track.stop());
      return;
    }
    owner.stream = stream;
    owner.step = 'audio';
    const node = owner.node = new AudioWorkletNode(ctx,'spark-meeting-microphone');
    ctx.createMediaStreamSource(stream).connect(node);
    node.connect(ctx.destination);
    stream.getAudioTracks()[0].onended = () => failMic(owner,'麦克风已断开，请检查设备。');
    node.onprocessorerror = () => failMic(owner,'采集异常，请检查麦克风后重试。');
    node.port.onmessage = event => {
      if (listening !== owner || !eligible(owner.card)) return;
      const frame = event.data;
      let total = 0;
      for (const sample of frame) total += sample * sample;
      const speech = Math.sqrt(total / frame.length) / 32768 > .008;
      if (owner.part) owner.part.push(frame,speech);
      else {
        owner.lead.push(frame);
        if (owner.lead.length > 7) owner.lead.shift();
        if (speech) owner.part = new Utterance(owner);
      }
    };
    owner.ready = true;
    if (owner.test) owner.timer = setTimeout(() => {
      if (listening === owner) stop();
    }, 15000);
    owner.card.draw();
  }

  function startBrowser(owner) {
    const card = owner.card;
    if (listening !== owner || !eligible(card)) return;
    const rec = owner.recognizer = new Recognition();
    let interim = '', started = false;
    rec.lang = 'zh-CN';
    rec.interimResults = rec.continuous = true;
    rec.onstart = () => {
      if (listening !== owner) { rec.stop(); return; }
      started = owner.ready = true;
      card.draw();
    };
    rec.onspeechstart = () => pending(card,rec,true);
    rec.onresult = event => {
      if (owner.recognizer !== rec || card.generation !== generation) return;
      interim = '';
      for (let i = event.resultIndex; i < event.results.length; i++) {
        const row = event.results[i];
        if (row.isFinal) deliver(card,row[0].transcript);
        else interim += row[0].transcript;
      }
      pending(card,rec,Boolean(interim));
      preview(card,interim);
    };
    rec.onerror = event => {
      if (event.error === 'no-speech' || event.error === 'aborted') return;
      const reason = {'not-allowed':micProblems.NotAllowedError,'audio-capture':'无法使用麦克风。',
        network:'浏览器听写网络异常。','service-not-allowed':'当前浏览器不支持此听写服务。'};
      failMic(owner, reason[event.error] || '浏览器听写中断。', Boolean(interim));
    };
    owner.finishBrowser = rec.onend = () => {
      if (owner.recognizer !== rec) return;
      if (interim) deliver(card,interim,false);
      preview(card,'');
      pending(card,rec,false);
      owner.recognizer = null;
      owner.ended?.();
      if (listening !== owner) return;
      if (!started) return failMic(owner,'浏览器未能开启听写，请检查权限。');
      setTimeout(() => {
        try { startBrowser(owner); } catch (error) { failMic(owner,error.message); }
      },300);
    };
    rec.start();
  }

  function failMic(owner, reason, incomplete=false) {
    if (owner.card.generation !== generation) return;
    owner.failed = true;
    const check = !owner.test && (incomplete || owner.part?.tail || owner.card.pending.size);
    if (owner === listening) stop();
    else if (active !== owner.card || listening) return;
    resume = null;
    owner.card.message(reason + (check ? ' 请核对最后一句。' : ''), true);
  }

  function disconnect(owner) {
    clearTimeout(owner.timer);
    owner.node?.disconnect();
    owner.stream?.getTracks().forEach(track => track.stop());
    owner.ctx?.close().catch(()=>{});
    owner.lead.length = 0;
  }

  async function stop({follow=false} = {}) {
    if (!follow) resume = null;
    const owner = listening, card = active;
    if (!owner) return card?.stopping;
    listening = null;
    if (follow && owner.follow && owner.ready && card.sessionId && !document.hidden) {
      resume = {account:card.account, engine:owner.engine};
    }
    disconnect(owner);
    const work = [];
    if (owner.recognizer) {
      work.push(new Promise(resolve => { owner.ended = resolve; }));
      try { owner.recognizer.stop(); } catch { owner.ended(); }
    }
    owner.part?.finish();
    for (const part of card.pending) if (part.finished) work.push(part.finished);
    // Let the final utterance drain, but never block the meeting indefinitely.
    let timer;
    card.stopping = Promise.race([Promise.all(work), new Promise(resolve => {
      timer = setTimeout(resolve, owner.recognizer ? 2000 : 8500);
    })]);
    card.draw();
    await card.stopping;
    clearTimeout(timer);
    if (owner.recognizer) {
      const rec = owner.recognizer;
      // A stalled Web Speech service may never fire onend. Preserve the last
      // preview once before aborting, without treating it as final text.
      owner.finishBrowser();
      try { rec.abort(); } catch {}
    }
    card.stopping = null;
    if (active === card) {
      if (owner.test && !owner.failed && !card.pending.size) {
        card.message(card.sample.textContent ? '试音完成，结果仅在下方显示。' :
          '试音没有收到文字，请检查麦克风输入后重试。', !card.sample.textContent);
      }
      card.draw();
      card.onBusy?.();
    }
  }

  async function detach(options) {
    const card = active;
    await stop(options);
    if (card && active === card) {
      active = null;
      card.box.remove();
    }
  }

  function reset() {
    generation++;
    member = null;
    resume = null;
    selected = '';
    const owner = listening;
    listening = null;
    if (owner) {
      disconnect(owner);
      try { owner.recognizer?.abort(); } catch {}
    }
    active?.box.remove();
    active = null;
    for (const part of [...inflight]) part.release();
    histories.clear();
  }

  const inflight = new Set();
  async function openPermission(card) {
    if (!eligible(card) || listening || busy() || card.opening) return;
    resume = null;
    card.stage.hidden = true;
    card.waitingPermission = card.opening = true;
    card.message('请在新标签页允许扩展使用麦克风，完成后回到侧栏重新开启。');
    try {
      await chrome.tabs.create({url:permissionPage()});
    } catch {
      card.waitingPermission = false;
      card.message('未能打开授权页，请重新加载评审侧栏后重试。', true);
    } finally {
      card.opening = false;
    }
  }

  // Chrome may be unable to display a permission prompt inside a side panel.
  // A returned grant is only informational. Listening needs fresh user consent.
  window.chrome?.runtime?.onMessage?.addListener((msg,sender) => {
    if (msg?.type !== 'spark-microphone-ready' || sender.id !== chrome.runtime.id ||
        sender.url !== permissionPage() || !active?.waitingPermission || listening) return;
    active.waitingPermission = false;
    active.message('麦克风已获授权。请重新开启听写。');
  });

  async function begin(card, follow, test=false) {
    if (!eligible(card) || listening || busy() || card.stopping) return;
    const engine = test ? 'gemini' : card.engine.value;
    if (engine === 'keyboard') {
      card.editor.focus();
      return card.message('已聚焦意见框。按 Win + H 开始系统听写。');
    }
    card.waitingPermission = false;
    if (permissionPage() && navigator.permissions?.query) {
      let state;
      try { state = (await navigator.permissions.query({name:'microphone'})).state; } catch {}
      if (!eligible(card) || listening || busy() || (!test && engine !== card.engine.value)) return;
      if (state === 'prompt' || state === 'denied') {
        resume = null;
        if (card.continuing) return card.message('麦克风权限已变化，请重新授权并开启。',true);
        return openPermission(card);
      }
    }
    card.sample.textContent = '';
    card.sample.hidden = true;
    const owner = listening = {card, engine, follow, test, lead:[]};
    card.message('');
    card.draw();
    card.onBusy?.();
    if (!test) api('voice/vocabulary?topic_id='+encodeURIComponent(card.topic))
      .then(data => { card.corrections = data.corrections; })
      .catch(error => { if (error.signedOut) failMic(owner,'登录已过期。'); });
    try {
      if (engine === 'gemini') await startGemini(owner);
      else startBrowser(owner);
    } catch (error) {
      if (listening !== owner) return;
      failMic(owner,owner.step === 'audio' ? '音频处理模块启动失败，请重新加载扩展。' :
        micProblems[error.name] || '无法开启麦克风，请检查设备后重试。');
    }
  }

  function element(parent,tag,text='',cls='') {
    const node = document.createElement(tag);
    node.className = cls;
    node.textContent = text;
    parent.append(node);
    return node;
  }
  function button(parent,text,action,cls='') {
    const node = element(parent,'button',text,cls);
    node.type = 'button';
    node.onclick = action;
    return node;
  }

  class Card {
    constructor(context) {
      Object.assign(this,context);
      this.generation = generation;
      this.account = JSON.stringify([this.member,this.week,this.sessionId]);
      this.key = JSON.stringify([this.account,String(this.topic),this.number]);
      this.history = histories.get(this.key) || {lines:[]};
      histories.set(this.key,this.history);
      this.pending = new Set();
      this.box = document.createElement('section');
      this.box.className = 'panel-voice';
      this.box.setAttribute('aria-label','个人语音输入');
      this.editor.before(this.box);
      const row = element(this.box,'div','','row');
      this.mic = button(row,'语音输入',()=>this.toggleMic(),'pv-mic');
      this.engine = element(row,'select');
      this.engine.setAttribute('aria-label','听写方式');
      this.engine.onchange = () => {
        resume = null;
        this.stage.hidden = true;
        selected = this.engine.value;
        this.message('');
        this.draw();
      };
      this.polish = button(row,'整理意见',()=>this.askPolish(),'pv-polish');
      const tools = element(this.box,'div','','row pv-tools');
      this.permission = button(tools,'麦克风授权与检测',()=>openPermission(this),'flat');
      this.permission.hidden = !permissionPage();
      this.test = button(tools,'Gemini 试音',()=>this.tryVoice(),'flat');
      this.test.hidden = true;
      this.configNote = element(this.box,'p','','pv-config');
      this.configNote.hidden = true;
      this.status = element(this.box,'p','','pv-status');
      this.status.setAttribute('role','status');
      this.sample = element(this.box,'div','','pv-sample');
      this.sample.hidden = true;
      this.cancelFollow = button(this.box,'下项自动继续听写 · 点击取消',()=>{
        resume = null;
        this.draw();
      },'flat');
      this.preview = element(this.box,'div','','pv-preview');
      this.preview.hidden = true;
      this.stage = element(this.box,'div','','pv-stage');
      this.stage.hidden = true;
      this.details = element(this.box,'details');
      element(this.details,'summary','本项原话 · 仅保留在侧栏');
      this.lines = element(this.details,'div','','pv-history');
      this.showHistory();
      this.draw();
    }

    async setup() {
      const config = await api('voice').catch(error=>({signedOut:error.signedOut, code:error.status,
        reason:'无法获取转写配置，请检查工作台连接。'}));
      if (active !== this) return;
      if (config.signedOut || config.code === 403 || config.code === 401) {
        resume = null;
        this.message(config.code === 403 ? '工作台未授权此账号使用语音，请核对委员会账号绑定。' :
          '登录已过期，请刷新侧栏后重新连接。',true);
        return;
      }
      const available = [];
      if (config.live && window.AudioContext && window.AudioWorkletNode &&
          navigator.mediaDevices?.getUserMedia) available.push(['gemini','Gemini 实时']);
      if (!available.length) {
        this.configNote.hidden = false;
        this.configNote.textContent = 'Gemini 不可用 · ' + (config.live ?
          '浏览器缺少麦克风或音频处理能力。' : config.reason || '请核对工作台转写配置。');
      } else if (this.member === 'xingtianchunyan') this.test.hidden = false;
      if (Recognition) available.push(['browser','浏览器听写']);
      available.push(['keyboard','Win + H']);
      for (const [value,label] of available) this.engine.add(new Option(label,value));
      const continuation = resume;
      resume = null;
      const continuing = continuation && continuation.account === this.account &&
        available.some(([v])=>v===continuation.engine);
      if (continuing) this.engine.value = continuation.engine;
      else if (available.some(([v])=>v===selected)) this.engine.value = selected;
      this.ready = true;
      this.draw();
      if (continuing) {
        this.continuing = true;
        try { await begin(this,true); } finally { this.continuing = false; }
      }
      if (this.history.unwritten) this.message('有语音未写入意见，请展开原话核对。',true);
    }

    draw() {
      const owner = listening?.card === this ? listening : null;
      const waiting = this.stopping || this.pending.size;
      this.mic.textContent = owner ? (owner.test ? '停止试音' : '停止听写') :
        this.engine.value === 'keyboard' ? '系统听写' : '语音输入';
      this.mic.setAttribute('aria-pressed',String(!!owner));
      this.mic.disabled = !this.ready || !owner && Boolean(waiting || this.polishing);
      this.engine.disabled = !this.ready || Boolean(owner || waiting || this.polishing);
      this.cancelFollow.hidden = !resume || resume.account !== this.account || !!owner;
      this.polish.disabled = !this.ready || Boolean(owner || waiting || this.polishing);
      this.test.disabled = this.polish.disabled;
      this.permission.disabled = Boolean(owner || waiting || this.polishing);
      this.status.classList.toggle('warn',!!this.warn);
      this.status.textContent = this.notice || (this.polishing ? '正在整理…' :
        owner ? (owner.ready ? '正在聆听' : '正在连接麦克风…') +
          (owner.test ? ' · 试音最多 15 秒，不写入留言' : owner.follow ? ' · 跟随本次会议' : ' · 仅本项目') :
        waiting ? '正在等待最后一句，请稍候。' : '');
      this.status.hidden = !this.status.textContent;
    }
    message(text,warn=false) {
      this.notice = text;
      this.warn = warn;
      this.draw();
    }
    showHistory() {
      this.details.hidden = !this.history.lines.length;
      this.lines.textContent = this.history.lines.join('\n');
    }
    prepare(text) {
      this.stage.replaceChildren();
      this.stage.hidden = false;
      element(this.stage,'p',text);
    }
    confirm(text,action) {
      const row = element(this.stage,'div','','row');
      button(row,text,()=>{
        this.stage.hidden = true;
        if (eligible(this)) action();
      },'primary');
      button(row,'取消',()=>{ this.stage.hidden = true; });
    }
    tryVoice() {
      if (this.test.hidden || this.test.disabled) return;
      resume = null;
      this.prepare('试音最多 15 秒。讲话后，语音和项目术语将通过工作台发送给 Google Gemini，可能计费。请只说测试短句，不含个人或保密内容。结果不会写入留言或提交。');
      this.confirm('同意并试音',()=>begin(this,false,true));
    }
    toggleMic() {
      if (listening) return stop();
      resume = null;
      this.draw();
      if (this.engine.value === 'keyboard') return begin(this,false);
      this.prepare((this.engine.value === 'gemini' ?
        '本人的语音和项目术语会经工作台发给 Google Gemini，可能计费。免费服务请勿发送保密内容或个人信息。' :
        '浏览器听写可能将语音发给浏览器厂商。') +
        '请戴耳机并取得参会人同意。文字只填入个人意见，需自行提交。');
      let follow;
      if (this.sessionId) {
        const label = element(this.stage,'label');
        follow = element(label,'input');
        follow.type = 'checkbox';
        element(label,'span','本次会议切换项目后继续听写');
      }
      this.confirm('同意并开启',()=>begin(this,Boolean(follow?.checked)));
    }
    askPolish() {
      const original = this.editor.value;
      if (!original.trim()) return this.message('请先填写具体意见。');
      this.prepare('将当前意见和术语发给工作台配置的 AI，可能计费。结果需自行核对。');
      this.confirm('确认整理',async()=>{
        if (original !== this.editor.value) return this.message('意见已变化，请重新整理。',true);
        this.polishing = true;
        this.message('');
        this.onBusy?.();
        try {
          const result = await api('voice/polish',{topic_id:this.topic,week:this.week,text:original});
          if (!eligible(this)) return;
          this.prepare('整理预览 · 请核对数字、条件和否定词');
          const edited = element(this.stage,'textarea');
          edited.setAttribute('aria-label','整理预览');
          edited.rows = 4;
          edited.value = result.text;
          this.confirm('采用整理结果',()=>{
            if (this.editor.value !== original || !edited.value.trim() || !replace(this,edited.value)) {
              this.message('内容已变化、为空或超长，已保留原文。',true);
            } else this.message('已填入个人意见，核对后自行提交。');
          });
        } catch (error) {
          this.message(error.message,true);
        } finally {
          this.polishing = false;
          if (active === this) { this.draw(); this.onBusy?.(); }
        }
      });
    }
  }

  async function attach(context) {
    if (member && member !== context.member) reset();
    const epoch = generation;
    if (active) await detach();
    if (epoch !== generation) return;
    member = context.member;
    const card = active = new Card(context);
    await card.setup();
  }
  window.PanelVoice = {attach,detach,busy,stop,reset,listening:()=>Boolean(listening)};
  window.addEventListener('pagehide',reset);
  document.addEventListener('visibilitychange',()=>{if(document.hidden) stop();});
})();
