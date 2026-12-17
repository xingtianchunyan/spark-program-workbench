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
    if (room.stale) return [];
    const phase = room.current.bucket;
    const majority = room.majority ?? room.current.majority;
    if (phase === 'in_progress') {
      const votes = {通过:['通过评审','同意拨款','完成'], 拒绝:['未通过评审','关闭']};
      return [...(votes[majority] || ['待定论']), '提醒更新', '暂无沟通'];
    }
    if (majority === '通过') return ['通过','有条件通过'];
    if (phase === 'pending' && (!majority || majority === '待定')) return [majority, '暂无沟通'].filter(Boolean);
    return ['待定','拒绝'].includes(majority) ? [majority] : [];
  }
  function validFunding(value) {
    const match = value.trim().match(/^(?:(?:\$|USD) *([0-9]{1,9}(?:\.[0-9]{1,2})?)|([0-9]{1,9}(?:\.[0-9]{1,2})?)(?: *(USD|[%％]))?)$/i);
    if (!match) return false;
    const amount = Number(match[1] || match[2]);
    return amount > 0 && (!['%', '％'].includes(match[3]) || amount <= 100);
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
    const progress = card.bucket === 'in_progress', majority = room.majority ?? card.majority;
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
      room.stale ? '项目或评审轮次已变更，只能暂缓。' : !majority &&
        (choices.length ? '尚未形成多数意见。' : '尚未形成多数意见，只能暂缓。')
    ].filter(Boolean);
    if (warnings.length) element(dialog, 'p', warnings.join('\n'), 'warn');
    const form = element(dialog, 'form');
    form.noValidate = true;
    const decision = field(form, '决议', 'select', 'decision');
    decision.required = true;
    if (progress && choices.length) element(decision, 'option', '请选择本次处理方式').value = '';
    for (const label of choices) element(decision, 'option', label === '待定论' ? '待定论 · 需回复' : label).value = label;
    element(decision, 'option', '暂缓本项，不起草').value = 'defer';
    if (!progress && !majority) decision.value = 'defer';
    const payout = element(element(form, 'label'), 'input');
    payout.type = 'checkbox';
    payout.name = 'payout';
    element(payout.parentElement, 'span', '同时同意拨款');
    const hint = element(form, 'p', '', 'meta');
    hint.setAttribute('aria-live', 'polite');
    const budget = field(form, progress ? '拨款比例或金额（美元）' : '确认立项金额（美元）', 'input', 'budget');
    budget.inputMode = progress ? 'text' : 'decimal';
    budget.autocomplete = 'off';
    budget.placeholder = progress ? '例如 40% 或 400 USD' : '手动填写会议批准的金额';
    const note = field(form, '纪要说明', 'textarea', 'note');
    note.rows = 3;
    note.maxLength = 4000;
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
      const value = decision.value, defer = value === 'defer', interim = value === '待定论';
      payout.parentElement.hidden = value !== '通过评审';
      if (value !== '通过评审') payout.checked = false;
      const paying = value === '同意拨款' || payout.checked;
      budget.required = paying || ['通过','有条件通过'].includes(value);
      budget.parentElement.hidden = !budget.required;
      if (!budget.required || progress) budget.value = '';
      hint.textContent = interim ? '告知申请人评审仍在进行，不作结论或拨款承诺。' :
        value === '暂无沟通' ? '仅记录纪要，不生成回复。' : paying ? '只记录拨款决议，不会执行付款。' :
        value === '通过评审' ? '仅通过本次评审。如需一并拨款，请勾选并填写比例或金额。' : '';
      note.required = value === '未通过评审';
      note.placeholder = note.required ? '请填写可向申请人说明的未通过原因（必填）' : '仅填写已达成共识的内容';
      note.parentElement.hidden = !value || defer || interim;
      summary.hidden = note.parentElement.hidden || value === '暂无沟通';
      submit.textContent = defer ? '暂缓并继续' : '写入纪要并继续';
      alert.textContent = '';
    }
    decision.onchange = payout.onchange = update;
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
      decision.disabled = budget.disabled = payout.disabled = submit.disabled = true;
      if (force) force.disabled = true;
      note.readOnly = true;
      summary.hidden = true;
      alert.textContent = '评审信息已变化，请返回讨论后重新核对。';
      cancel.focus();
    }};
    if (majority && choices.length && opinions.some(o => o.username !== 'xingtianchunyan' && o.note?.trim())) {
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
      if (!decision.value) return reject(decision, '请选择本次处理方式。');
      if (budget.required && !(progress ? validFunding(amount) :
          /^\d{1,9}(?:\.\d{1,2})?$/.test(amount) && Number(amount) > 0)) {
        return reject(budget, progress ? '请填写正数美元金额或不超过 100% 的正比例，最多两位小数。' :
          '请填写大于零的美元金额，整数最多九位，最多保留两位小数。');
      }
      const explanation = note.parentElement.hidden ? '' : note.value.trim();
      if (note.required && !explanation) return reject(note, '请在纪要说明中填写未通过原因。');
      if (explanation.length > note.maxLength) return reject(note, '纪要说明最多 4000 字。');
      if (force && !force.checked) return reject(force, '请先核对未完成项，或返回讨论。');
      finish({...guard, defer, force:!!force?.checked,
        decision:defer ? '' : payout.checked ? '通过评审 + 同意拨款' : decision.value,
        budget:amount, note:explanation});
    };
    dialog.showModal();
    return result;
  }

  window.PanelHost = {confirm:confirmCard, sync, open:() => Boolean(active?.dialog.open)};
})();
