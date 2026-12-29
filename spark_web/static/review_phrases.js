/* 审阅队列 · 常用句式浮动便签（独立模块，通过 window.reviewPhraseHost 与主程序桥接） */
(() => {
  const host = window.reviewPhraseHost;
  if (!host) return;
  const $ = s => document.querySelector(s);
  const layer = $('#phraseLayer'), cardsBox = $('#phraseCards'), statusEl = $('#phraseStatus');
  const openBtn = $('#reviewPhrases');
  if (!layer || !cardsBox || !openBtn) return;

  // The height of the shared header and the wrapping toolbar can change independently.
  const topbar = document.querySelector('.topbar'), toolbar = $('#phraseToolbar');
  const resize = new ResizeObserver(() => {
    layer.style.setProperty('--phrase-top', (topbar.offsetHeight + 8) + 'px');
    layer.style.setProperty('--phrase-height', toolbar.offsetHeight + 'px');
  });
  resize.observe(topbar);
  resize.observe(toolbar);

  let notes = [], shareAll = false, loaded = false, globalBusy = false;
  const cardBusy = new Set();

  const me = () => host.username();
  const posKey = id => `sparkPhrasePos:${me()}:${id}`;
  const isOwner = n => n.owner_username === me();
  const scopeLabel = n => n.share_scope === 'shared' ? '单独公开'
    : n.share_scope === 'share_all' ? '因总开关公开' : '私有';

  function setStatus(text) { statusEl.textContent = text || ''; }

  function defaultPos(index) {
    return { x: 276 + (index % 4) * 44, y: 168 + (index % 4) * 40 };
  }
  function loadPos(id, index) {
    try {
      const raw = localStorage.getItem(posKey(id));
      if (raw) {
        const p = JSON.parse(raw);
        if (Number.isFinite(p.x) && Number.isFinite(p.y)) return p;
      }
    } catch { /* 忽略损坏的本地位置 */ }
    return defaultPos(index);
  }
  function savePos(id, x, y) {
    try { localStorage.setItem(posKey(id), JSON.stringify({ x, y })); } catch { /* 存储不可用时跳过 */ }
  }
  function clampPos(card, x, y) {
    const w = card.offsetWidth || 340, h = card.offsetHeight || 200;
    return {
      x: Math.max(8, Math.min(x, window.innerWidth - w - 8)),
      y: Math.max(8, Math.min(y, window.innerHeight - Math.min(h, 120) - 8)),
    };
  }

  function makeDraggable(card, note) {
    const head = card.querySelector('.phrase-head');
    head.addEventListener('pointerdown', ev => {
      if (ev.target.closest('button,input,textarea,label')) return;
      ev.preventDefault();
      const startX = ev.clientX - card.offsetLeft, startY = ev.clientY - card.offsetTop;
      head.setPointerCapture(ev.pointerId);
      const move = e2 => {
        const p = clampPos(card, e2.clientX - startX, e2.clientY - startY);
        card.style.left = `${p.x}px`;
        card.style.top = `${p.y}px`;
      };
      const up = e2 => {
        head.removeEventListener('pointermove', move);
        head.removeEventListener('pointerup', up);
        head.removeEventListener('pointercancel', up);
        savePos(note.id, card.offsetLeft, card.offsetTop);
      };
      head.addEventListener('pointermove', move);
      head.addEventListener('pointerup', up);
      head.addEventListener('pointercancel', up);
    });
  }

  async function call(route, payload) {
    return host.api(route, { method: 'POST', body: JSON.stringify(payload || {}) });
  }

  function copyText(text) {
    if (navigator.clipboard?.writeText) {
      return navigator.clipboard.writeText(text).then(() => true).catch(() => fallbackCopy(text));
    }
    return Promise.resolve(fallbackCopy(text));
  }
  function fallbackCopy(text) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    ta.remove();
    return ok;
  }

  function insertIntoDraft(note) {
    const editor = host.reviewEditor && host.reviewEditor();
    if (!editor) { host.toast('未找到草稿编辑框，请先进入审阅队列并选中一份草稿'); return; }
    editor.focus();
    editor.setRangeText(note.content, editor.selectionStart, editor.selectionEnd, 'end');
    editor.dispatchEvent(new Event('input', { bubbles: true }));
    host.toast('已把句式插入草稿光标处（仅标为未保存修改，不会自动提交）');
  }

  function render() {
    cardsBox.innerHTML = '';
    if (!notes.length) {
      const empty = document.createElement('div');
      empty.className = 'phrase-empty';
      empty.textContent = '还没有常用句式，点击工具条上的「＋ 新建句式」创建第一张便签。';
      cardsBox.appendChild(empty);
      return;
    }
    notes.forEach((note, index) => cardsBox.appendChild(buildCard(note, index)));
  }

  function buildCard(note, index) {
    const card = document.createElement('div');
    card.className = 'phrase-card';
    card.dataset.noteId = String(note.id);
    const p = clampPos(card, ...Object.values(loadPos(note.id, index)));
    card.style.left = `${p.x}px`;
    card.style.top = `${p.y}px`;

    const head = document.createElement('div');
    head.className = 'phrase-head';
    const title = document.createElement('span');
    title.className = 'phrase-title';
    title.textContent = note.title || '未命名句式';
    const meta = document.createElement('span');
    meta.className = 'muted';
    meta.textContent = `${note.owner_username} · ${scopeLabel(note)}`;
    head.append(title, meta);

    const content = document.createElement('textarea');
    content.className = 'phrase-content';
    content.value = note.content;

    const actions = document.createElement('div');
    actions.className = 'phrase-actions';
    const saveBtn = document.createElement('button');
    saveBtn.textContent = '保存';
    const copyBtn = document.createElement('button');
    copyBtn.textContent = '复制';
    const insertBtn = document.createElement('button');
    insertBtn.textContent = '插入草稿';
    insertBtn.className = 'primary';
    const err = document.createElement('span');
    err.className = 'phrase-error';

    const foot = document.createElement('span');
    foot.className = 'muted';
    foot.style.cssText = 'font-size:11px;flex-basis:100%';
    foot.textContent = `最后由 ${note.updated_by} 修改 · ${host.fmtDate(note.updated_at)}`;

    actions.append(saveBtn, copyBtn, insertBtn);

    if (isOwner(note)) {
      const shareLabel = document.createElement('label');
      shareLabel.className = 'phrase-share';
      const shareCheck = document.createElement('input');
      shareCheck.type = 'checkbox';
      shareCheck.className = 'check';
      shareCheck.checked = note.shared;
      shareLabel.append(shareCheck, document.createTextNode('公开此便签'));
      const delBtn = document.createElement('button');
      delBtn.textContent = '删除';
      delBtn.className = 'danger';
      actions.append(shareLabel, delBtn);

      shareCheck.onchange = async () => {
        if (cardBusy.has(note.id)) { shareCheck.checked = !shareCheck.checked; return; }
        cardBusy.add(note.id);
        err.textContent = '';
        try {
          const updated = await call('/api/review-phrases/share', {
            id: note.id, revision: note.revision, shared: shareCheck.checked,
          });
          Object.assign(note, updated);
          title.textContent = note.title || '未命名句式';
          meta.textContent = `${note.owner_username} · ${scopeLabel(note)}`;
          foot.textContent = `最后由 ${note.updated_by} 修改 · ${host.fmtDate(note.updated_at)}`;
          host.toast(shareCheck.checked ? '已公开这张便签' : '已取消这张便签的单独公开');
        } catch (e2) {
          shareCheck.checked = note.shared;
          err.textContent = String(e2.error || e2.message || e2);
        } finally { cardBusy.delete(note.id); }
      };

      delBtn.onclick = async () => {
        if (cardBusy.has(note.id)) return;
        if (!window.confirm(`确定删除便签「${note.title || '未命名句式'}」吗？此操作对所有成员生效。`)) return;
        if (!window.confirm('再次确认：删除后无法恢复，仍要删除吗？')) return;
        cardBusy.add(note.id);
        err.textContent = '';
        try {
          await call('/api/review-phrases/delete', { id: note.id });
          notes = notes.filter(n2 => n2.id !== note.id);
          render();
          host.toast('便签已删除');
        } catch (e2) {
          err.textContent = String(e2.error || e2.message || e2);
        } finally { cardBusy.delete(note.id); }
      };
    }

    saveBtn.onclick = async () => {
      if (cardBusy.has(note.id)) return;
      cardBusy.add(note.id);
      err.textContent = '';
      try {
        const updated = await call('/api/review-phrases/update', {
          id: note.id, revision: note.revision,
          title: note.title, content: content.value,
        });
        Object.assign(note, updated);
        content.value = note.content;
        title.textContent = note.title || '未命名句式';
        foot.textContent = `最后由 ${note.updated_by} 修改 · ${host.fmtDate(note.updated_at)}`;
        host.toast('句式已保存');
      } catch (e2) {
        err.textContent = `${e2.error || e2.message || e2}（你的修改仍保留在文本框中，可刷新后重试）`;
      } finally { cardBusy.delete(note.id); }
    };

    copyBtn.onclick = async () => {
      const ok = await copyText(content.value);
      host.toast(ok ? '句式内容已复制' : '复制失败，请手动选择文本复制');
    };
    insertBtn.onclick = () => insertIntoDraft({ ...note, content: content.value });

    title.ondblclick = () => {
      if (!isOwner(note) && note.share_scope === 'private') return;
      const next = window.prompt('修改便签标题：', note.title || '');
      if (next === null) return;
      note.title = next.trim().slice(0, 200);
      title.textContent = note.title || '未命名句式';
      err.textContent = '标题已修改，点击「保存」后生效';
    };

    card.append(head, content, actions, err, foot);
    makeDraggable(card, note);
    return card;
  }

  async function load() {
    if (globalBusy) return;
    globalBusy = true;
    setStatus('加载中…');
    try {
      const data = await host.api('/api/review-phrases');
      notes = data.notes || [];
      shareAll = !!data.share_all;
      $('#phraseShareAll').checked = shareAll;
      loaded = true;
      setStatus(`共 ${notes.length} 张便签`);
      render();
    } catch (e2) {
      const msg = String(e2.error || e2.message || e2);
      setStatus(msg);
      host.toast(`常用句式加载失败：${msg}`, true);
    } finally { globalBusy = false; }
  }

  openBtn.onclick = () => {
    layer.hidden = !layer.hidden;
    if (!layer.hidden) load();
  };
  $('#phraseClose').onclick = () => { layer.hidden = true; };
  $('#phraseRefresh').onclick = () => load();

  $('#phraseNew').onclick = async () => {
    if (globalBusy) return;
    globalBusy = true;
    setStatus('创建中…');
    try {
      const note = await call('/api/review-phrases', {
        title: '未命名句式', content: '（在此输入常用句式，然后点击保存）',
      });
      notes.unshift(note);
      setStatus(`共 ${notes.length} 张便签`);
      render();
      const card = cardsBox.querySelector(`[data-note-id="${note.id}"]`);
      const ta = card && card.querySelector('.phrase-content');
      if (ta) { ta.focus(); ta.select(); }
    } catch (e2) {
      const msg = String(e2.error || e2.message || e2);
      setStatus(msg);
      host.toast(`新建句式失败：${msg}`, true);
    } finally { globalBusy = false; }
  };

  $('#phraseShareAll').onchange = async ev => {
    if (globalBusy) { ev.target.checked = !ev.target.checked; return; }
    const enabled = ev.target.checked;
    globalBusy = true;
    setStatus('更新便签库公开开关…');
    try {
      const data = await call('/api/review-phrases/share-all', { share_all: enabled });
      shareAll = !!data.share_all;
      host.toast(enabled
        ? '已公开你的整个便签库（单独公开的便签不受影响）'
        : '已关闭整库公开；单独公开的便签仍保持公开');
      await load();
    } catch (e2) {
      ev.target.checked = shareAll;
      setStatus(String(e2.error || e2.message || e2));
    } finally { globalBusy = false; }
  };
})();
