/* The server applies the resolution and advances the agenda together. This dialog
   only prepares a request bound to the exact meeting snapshot the host reviewed. */
(() => {
  'use strict';
  let active = null;

  function element(parent, tag, text, cls) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    parent.append(node);
    return node;
  }
  function action(parent, title, fn) {
    const b = element(parent, 'button', title);
    b.type = 'button';
    b.onclick = fn;
    return b;
  }
  function field(parent, label, tag, name) {
    const el = element(element(parent, 'label', label, 'host-field'), tag);
    el.name = name;
    return el;
  }
  function options(room) {
    // Mirror the permitted directions in weekly_minutes.confirm, never infer votes here.
    const majority = room.majority;
    if (room.stale || !['通过', '待定', '拒绝'].includes(majority)) return [];
    if (room.current.bucket !== 'in_progress') {
      return majority === '通过' ? ['通过', '有条件通过'] : [majority];
    }
    return ['反馈', ...(majority === '通过' ? ['完成'] : majority === '拒绝' ? ['关闭'] : [])];
  }
  function canConfirm(room) {
    return room?.active && room.phase === 'discussion' && room.current && room.member &&
      room.host === room.member && room.session_id && Number.isInteger(room.revision) && room.token;
  }
  function sync(room) {
    if (active) active.sync(room);
  }

  function offerSummary(parent, guard, note, current, finish) {
    const consent = element(parent, 'div');
    consent.hidden = true;
    element(consent, 'p', '将本项已提交的委员意见发送到工作台配置的 AI 服务，可能产生费用。', 'warn');
    const ask = action(parent, 'AI 整理意见', () => {
      consent.hidden = false;
      ask.hidden = true;
      start.focus();
    });
    const message = element(parent, 'p', '', 'meta');
    message.setAttribute('role', 'status');
    const preview = element(parent, 'p', '', 'box');
    const use = action(parent, '用作纪要说明', () => {
      if (!current() || parent.hidden || !preview.textContent) return;
      note.value = preview.textContent;
      preview.hidden = use.hidden = true;
      message.textContent = '已填入，请核对内容后再提交。';
      note.focus();
    });
    preview.hidden = use.hidden = true;
    const start = action(consent, '确认并整理', async () => {
      if (!current() || parent.hidden || consent.hidden) return;
      consent.hidden = true;
      message.textContent = '正在整理，仍可手动填写。';
      try {
        const result = await api('live-meeting/suggest', {session_id:guard.session_id, token:guard.token});
        if (!current()) return;
        const suggestion = String(result.text || '').trim();
        if (!suggestion || suggestion.length > note.maxLength) throw Error('建议为空或过长。');
        message.textContent = '请核对共识、数字和否定措辞。采用后将替换纪要说明。';
        preview.textContent = suggestion;
        preview.hidden = use.hidden = false;
      } catch (err) {
        if (!current()) return;
        if (err.signedOut) { finish(null); return; }
        message.textContent = err.message + ' 可继续手动填写。';
        ask.hidden = false;
      }
    });
    action(consent, '取消', () => {
      consent.hidden = true;
      ask.hidden = false;
      ask.focus();
    });
  }

  async function confirmCard(room) {
    if (active || !canConfirm(room)) return null;
    const {current:card, host, session_id, revision, token, missing=[], busy=[], opinions=[]} = room;
    const guard = {action:'next', session_id, revision, token};
    const choices = options(room);
    const dialog = element(document.body, 'dialog', '', 'host-dialog');
    dialog.setAttribute('aria-labelledby', 'host-title');
    element(dialog, 'h2', '确认评审完毕').id = 'host-title';
    element(dialog, 'strong', '#' + card.topic_id + ' ' + card.title);
    if (opinions.length) {
      const details = element(dialog, 'details');
      const votes = Object.entries(room.votes || {}).map(([k,n]) => k + ' ' + n + ' 票').join(' · ');
      element(details, 'summary', '委员意见 · ' + (votes || opinions.length + ' 条'));
      for (const item of opinions) {
        const box = element(details, 'div', '', 'box');
        element(box, 'strong', [item.username, item.decision || '留言',
          item.counted_as && '计入' + item.counted_as, item.origin_week && '沿用 ' + item.origin_week
        ].filter(Boolean).join(' · '));
        if (item.note) element(box, 'p', item.note);
      }
    }
    const warnings = [
      missing.length && '尚未表决的委员有 ' + missing.join('、') + '。',
      busy.length && busy.join('、') + ' 仍在录入、转写或等待提交。',
      room.warning,
      room.stale ? '项目或评审轮次已变更，只能暂缓。' : !choices.length && '尚未形成多数，只能暂缓。'
    ].filter(Boolean);
    if (warnings.length) element(dialog, 'p', warnings.join('\n'), 'warn');
    const form = element(dialog, 'form');
    form.noValidate = true;
    const decision = field(form, '决议', 'select', 'decision');
    for (const label of choices) element(decision, 'option', label);
    element(decision, 'option', '暂缓本项，不起草').value = 'defer';
    const budget = field(form, '确认立项金额（美元）', 'input', 'budget');
    budget.inputMode = 'decimal';
    budget.autocomplete = 'off';
    budget.placeholder = '手动填写会议批准的金额';
    const note = field(form, '纪要说明', 'textarea', 'note');
    note.rows = 3;
    note.maxLength = 4000;
    note.placeholder = card.bucket === 'in_progress' ? '必填，记录进展反馈或结论' : '仅填写已达成共识的内容';
    note.value = card.suggested_note || '';
    const summary = element(form, 'section');
    let force;
    if (missing.length || busy.length) {
      const check = element(form, 'label');
      force = element(check, 'input');
      force.type = 'checkbox';
      force.name = 'force';
      force.required = true;
      element(check, 'span', '已核对未完成项，仍要继续');
    }
    const alert = element(form, 'p', '', 'warn');
    alert.setAttribute('role', 'alert');
    const row = element(form, 'div', '', 'row');
    const cancel = action(row, '返回讨论', () => finish(null));
    const submit = element(row, 'button', '', 'primary');
    submit.type = 'submit';
    function update() {
      const defer = decision.value === 'defer';
      budget.required = ['通过','有条件通过'].includes(decision.value);
      budget.parentElement.hidden = !budget.required;
      note.required = !defer && card.bucket === 'in_progress';
      note.parentElement.hidden = summary.hidden = defer;
      submit.textContent = defer ? '暂缓并继续' : '写入纪要并继续';
      alert.textContent = '';
    }
    decision.onchange = update;
    update();

    let resolve;
    const result = new Promise(done => { resolve = done; });
    function finish(value) {
      if (active?.dialog !== dialog) return;
      active = null;
      dialog.close();
      dialog.remove();
      resolve(value);
    }
    const current = () => dialog.open && !submit.disabled;
    active = {dialog, sync(next) {
      if (!canConfirm(next) || next.host !== host || next.session_id !== session_id ||
          next.current.topic_id !== card.topic_id) { finish(null); return; }
      if (submit.disabled || (next.revision === revision && next.token === token)) return;
      // Allow copying the host's text, but never reuse the acknowledgement or amount.
      decision.disabled = budget.disabled = submit.disabled = true;
      if (force) force.disabled = true;
      note.readOnly = true;
      summary.hidden = true;
      alert.textContent = '评审信息已变化，请返回讨论后重新核对。';
      cancel.focus();
    }};
    if (choices.length && opinions.some(o => o.username !== 'xingtianchunyan' && o.note?.trim())) {
      offerSummary(summary, guard, note, current, finish);
    }
    dialog.onclose = () => finish(null);
    budget.onkeydown = event => { if (event.key === 'Enter') event.preventDefault(); };
    form.onsubmit = event => {
      event.preventDefault();
      if (!current() || event.submitter !== submit) return;
      const defer = decision.value === 'defer';
      const amount = budget.required ? budget.value.trim() : '';
      function reject(field, text) {
        alert.textContent = text;
        field.focus();
      }
      if (budget.required && (!/^\d{1,9}(?:\.\d{1,2})?$/.test(amount) || Number(amount) <= 0)) {
        return reject(budget, '请填写大于零的美元金额，整数最多九位，最多保留两位小数。');
      }
      if (note.required && !note.value.trim()) return reject(note, '请填写纪要说明。');
      if (!defer && note.value.trim().length > note.maxLength) return reject(note, '纪要说明最多 4000 字。');
      if (force && !force.checked) return reject(force, '请先核对未完成项，或返回讨论。');
      finish({...guard, defer, force:!!force?.checked, decision:defer ? '' : decision.value,
        budget:amount, note:defer ? '' : note.value.trim()});
    };
    dialog.showModal();
    return result;
  }

  window.PanelHost = {confirm:confirmCard, sync, open:() => Boolean(active?.dialog.open)};
})();
