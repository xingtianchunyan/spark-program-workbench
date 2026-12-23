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
  const scenes = {progress:'日常项目跟进', milestone:'阶段性交付评审', final:'最终交付评审'};
  const partial = ['部分通过并结项', '关停并部分拨款'];
  const stops = ['关停项目', '关停且不再拨款'];
  const portion = value => partial.includes(value) || value === '通过评审';
  function fundingFor(value, approve) {
    if (value === '通过并结项') return 'all';
    if (partial.includes(value) || (value === '通过评审' && approve)) return 'approve';
    if (value === '待补充说明') return 'defer';
    if (stops.includes(value)) return 'stop';
    return 'none';
  }
  function sceneChoices(execution, rules) {
    if (!Object.hasOwn(scenes, execution.scene)) return [];
    const labels = execution.choices || execution.scenes?.[execution.scene] || rules?.execution?.[execution.scene];
    return Array.isArray(labels) ? labels.filter(item => typeof item === 'string' && item) : [];
  }
  // No exchange rate. Use integer shannons so a percentage always refers to the locked grant.
  function shannons(ckb) {
    if (!/^\d{1,21}(?:\.\d{1,8})?$/.test(ckb)) return null;
    const [whole, fraction=''] = ckb.split('.');
    return BigInt(whole + fraction.padEnd(8, '0'));
  }
  function ckbText(value) {
    return (value / 100000000n).toString() +
      ('.' + (value % 100000000n).toString().padStart(8,'0')).replace(/0+$/, '').replace(/\.$/, '');
  }
  function estimate(funds, action, amount, value) {
    const {grant_usd, grant_ckb, paid_ckb, reserved_ckb} = funds;
    const total = shannons(grant_ckb), paid = shannons(paid_ckb), reserved = shannons(reserved_ckb);
    const cents = usd => BigInt(usd.replace(/[^\d.]/g, '').replace(/^(\d+)(?:\.(\d+))?$/,
      (_, integral, decimals='') => integral + decimals.padEnd(2,'0')));
    if (!total || paid === null || reserved === null || !/^\d{1,9}(?:\.\d{1,2})?$/.test(grant_usd) ||
        !cents(grant_usd)) return {error:'请核对固定总额、已付和已批未付金额。无记录时请先核实，确认为零再填 0。'};
    const available = total - paid - reserved;
    if (available < 0n) return {error:'已付与已批未付合计超过立项总量，请核对。'};
    if (action === 'all') return {amount:available};
    if (!validFunding(amount)) return {error:'请填写本次占立项总额的比例或美元金额。'};
    const ratio = /[%％]$/.test(amount) ? 10000n : cents(grant_usd);
    const portion = cents(amount);
    const result = total * portion / ratio;
    if (result > available || portion > ratio || result <= 0n) return {error:'请核对金额，本次新增批准不能超过尚未批准余额或小于最小单位。'};
    if (partial.includes(value) && result >= available) return {error:'部分拨款应少于尚未批准余额。'};
    return {amount:result};
  }

  // Only build these controls for servers advertising per-project execution decisions.
  function executionFields(form, ex, decision, payout, budget) {
    const controls = {};
    function input(where, key, label, tag='input', preset=ex[key]) {
      const el = controls[key] = field(where, label, tag, key);
      if (tag === 'textarea') {
        el.rows = 3;
        el.maxLength = key === 'checklist' ? 12000 : 4000;
      }
      if (tag === 'input') {
        el.type = 'text';
        el.autocomplete = 'off';
        el.onkeydown = event => { if (event.key === 'Enter') event.preventDefault(); };
      }
      if (preset != null) el.value = String(preset);
      return el;
    }
    const funds = element(form, 'section', '', 'host-fields');
    element(funds, 'strong', '立项通知锁定的资金');
    if (ex.warning) element(funds, 'p', ex.warning, 'warn');
    for (const [name, label] of Object.entries({
      grant_source:'立项依据',grant_usd:'资助总额（USD）',grant_ckb:'资助总量（CKB）',
      paid_ckb:'实际已付（CKB）',reserved_ckb:'已批准未付（CKB）'
    })) {
      const f = input(funds,name,label);
      if (name !== 'grant_source') f.inputMode = 'decimal';
      if (name.startsWith('grant_') && f.value) f.readOnly = true;
      f.oninput = preview;
    }
    const calc = element(funds, 'p', '', 'accent');
    calc.setAttribute('role','status');
    const extra = element(form, 'section', '', 'host-fields');
    const level = input(extra, 'reminder_level', '提醒类型', 'select');
    for (const [key,label] of Object.entries({first:'提醒首次更新',gentle:'提醒恢复更新',strong:'加强提醒',final:'最终通知'}))
      element(level,'option',label).value = key;
    level.value = ex.reminder_level || 'gentle';
    if (!level.value) level.value = 'gentle';
    const milestone = input(extra,'milestone_id','评审期次（可选）');
    milestone.placeholder = '例如 M2';
    const summary = element(extra, 'details');
    element(summary,'summary','核验事项与后续跟进');
    input(summary, 'request_floor', '事项楼层').inputMode = 'numeric';
    const primarySummary=ex.primary_summary || ex.request_summary;
    input(summary, 'request_summary', '本轮事项', 'textarea', primarySummary);
    input(summary, 'checklist', '交付与核验记录', 'textarea');
    input(summary, 'follow_up', '后续要求（可公开）', 'textarea');
    input(summary, 'internal_note', '仅供内部核对', 'textarea', '');
    function values(section) {
      return Object.fromEntries([...section.querySelectorAll('[name]')].map(f=>[f.name, f.value.trim()]));
    }
    const partialEditor=ex.partial_settlement&&globalThis.PartialSettlement?.editor(budget,()=>values(funds),
      {correct:extra,changed:preview});
    // Interpret a percentage as an installment before rendering the locked-grant preview.
    budget.oninput = preview;
    let partialActive=false;
    function preview() {
      if (funds.hidden) return;
      if(partialActive){
        const q=partialEditor.refresh();
        calc.textContent=q.grant?'预计本次新增批准 '+ckbText(q.grant)+' CKB，仅批准，尚未发放。':'';
        if(partialEditor.condition.value==='after')summary.open=true;
        return q.error;
      }
      const result = estimate(values(funds), fundingFor(decision.value,payout.checked),budget.value.trim(),decision.value);
      calc.className = result.error ? 'warn' : 'accent';
      calc.textContent = result.error || '预计新增批准 ' + ckbText(result.amount) + ' CKB。以工作台核算为准，不执行付款。';
      return result.error;
    }
    function update(value) {
      const funding = fundingFor(value,payout.checked);
      funds.hidden = !['all','approve'].includes(funding);
      if(partialEditor){
        partialActive=value==='部分通过并结项';
        partialEditor.reset(partialActive);
        partialEditor.showCondition(partialActive,'none');
      }
      extra.hidden = !value || value === 'defer' || value === '待定论';
      level.parentElement.hidden = value !== '提醒更新';
      milestone.parentElement.hidden = ex.scene !== 'milestone';
      preview();
    }
    function read(reject) {
      const value = decision.value;
      const payload = {review_scene:ex.scene};
      if (extra.hidden) {
        if (ex.request_floor) payload.request_floor = String(ex.request_floor);
        if (primarySummary) payload.request_summary = primarySummary;
        return payload;
      }
      payload.funding_action = fundingFor(value,payout.checked);
      if (!funds.hidden) {
        if (!controls.grant_source.value.trim()) return reject(controls.grant_source,'请填写立项通知依据。');
        if(partialActive){
          const terms=partialEditor.read();
          if(terms.error)return reject(budget,terms.error);
          if(terms.settlement_condition==='after'&&!controls.follow_up.value.trim()){
            summary.open=true;
            return reject(controls.follow_up,'请填写结项后需要补正的报告内容。');
          }
          Object.assign(payload,terms,{settlement_status:'approved'});
        }else{
          const error = preview();
          if (error) return reject(budget.required ? budget : controls.paid_ckb, error);
        }
        Object.assign(payload,values(funds));
      }
      if (!level.parentElement.hidden) payload.reminder_level = level.value;
      if (!milestone.parentElement.hidden && milestone.value.trim()) {
        if (!/^M?[1-9]\d{0,3}$/i.test(milestone.value.trim())) return reject(milestone,'期次请填写 M1 到 M9999。');
        payload.milestone_id = milestone.value.trim();
      }
      const fields = values(summary);
      if (fields.request_floor && !/^[1-9]\d{0,8}$/.test(fields.request_floor)) {
        summary.open = true;
        return reject(controls.request_floor,'请核对事项楼层。');
      }
      if (value === '通过并结项' || value === '部分通过并结项' || value.startsWith('关停')) payload.notice_format = 'short';
      if (value === '肯定与鼓励' && !fields.request_summary && !fields.checklist && !form.elements.note.value.trim())
        return reject(form.elements.note,'请在纪要说明中记录值得肯定的具体进展。');
      return Object.assign(payload,fields);
    }
    return {read, update};
  }

  function options(room) {
    // Mirror the permitted directions in weekly_minutes.confirm, never infer votes here.
    if (room.stale) return [];
    const phase = room.current.bucket;
    const majority = room.majority ?? room.current.majority;
    if (phase === 'in_progress') {
      const ex = room.current.execution;
      if (ex && !ex.legacy) {
        const choices = sceneChoices(ex,room.ballot_rules);
        if (!choices.length) return [];
        const available = choices.filter(c => c === majority || (!majority && ex.scene === 'progress' && c !== '关停项目'));
        if (!majority) available.push('待定论');
        return available;
      }
      const votes = {通过:['通过评审','同意拨款','完成'], 拒绝:['未通过评审','关闭']};
      return [...(votes[majority] || ['待定论']), '提醒更新', '暂无沟通'];
    }
    if (majority === '通过') return ['通过','有条件通过'];
    if (phase === 'pending' && (!majority || majority === '待定'))
      return [majority, '暂无沟通', room.current.timeout_hint && '因超时关停'].filter(Boolean);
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
    let beforeSuggestion = '';
    const preview = element(parent, 'p', '', 'box');
    const use = action(parent, '用作纪要说明', () => {
      if (!current() || parent.hidden || !preview.textContent) return;
      if (note.value !== beforeSuggestion && !confirm('手填说明已有变化，确认替换为建议文字？')) return;
      note.value = preview.textContent;
      preview.hidden = use.hidden = true;
      message.textContent = '已填入，请核对内容后再提交。';
      note.focus();
    });
    preview.hidden = use.hidden = true;
    const start = action(consent, '确认并整理', async () => {
      if (!current() || parent.hidden || consent.hidden) return;
      consent.hidden = true;
      beforeSuggestion = note.value;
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
    const ex = progress && !room.stale && !card.execution?.legacy ? card.execution : null;
    const dialog = element(document.body, 'dialog', '', 'host-dialog');
    dialog.setAttribute('aria-labelledby', 'host-title');
    element(dialog, 'h2', '确认评审完毕').id = 'host-title';
    element(dialog, 'strong', '#' + card.topic_id + ' ' + card.title);
    if (ex) {
      const scene=element(dialog,'p',scenes[ex.scene],'accent');
      if (ex.request_floor && typeof floorLink==='function') {
        scene.append(' · ');
        floorLink(scene,card.topic_id,ex.request_floor,'本轮事项 #'+ex.request_floor);
      }
      if (ex.reason) element(dialog,'p',ex.reason,'meta');
    }
    if (opinions.length) {
      const details = element(dialog, 'details');
      const votes = Object.entries(room.votes || {}).map(([k,n]) => k + ' ' + n + ' 票').join(' · ');
      element(details, 'summary', '委员意见 · ' + (votes || opinions.length + ' 条'));
      for (const item of opinions) {
        const box = element(details, 'div', '', 'box');
        element(box, 'strong', [item.username, item.decision || '留言', item.budget && (globalThis.PartialSettlement?.label(item)||'建议 ' + item.budget),
          item.counted_as && '计入' + item.counted_as, item.origin_week && '沿用 ' + item.origin_week
        ].filter(Boolean).join(' · '));
        if (item.note) element(box, 'p', item.note);
      }
    }
    const proposed = ex ? opinions.filter(o => o.decision === majority && o.review_scene === ex.scene &&
      o.username !== 'xingtianchunyan').map(o => o.decision==='部分通过并结项'&&o.budget&&globalThis.PartialSettlement?
        PartialSettlement.label(o):o.budget || '未填') : [];
    const warnings = [
      proposed.some(x => x !== '未填') && (new Set(proposed).size > 1 ?
        '委员提出的拨款金额有差异，请核对后手动确认。' : (majority==='部分通过并结项'?'委员建议 ':'委员建议拨款 ') + proposed[0] + '，请核对本次安排。'),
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
    const execution = ex && executionFields(form, ex, decision, payout, budget);
    const note = field(form, ex ? '纪要说明（可公开）' : '纪要说明', 'textarea', 'note');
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
      const paying = value === '同意拨款' || payout.checked || partial.includes(value);
      budget.required = paying || ['通过','有条件通过'].includes(value);
      budget.parentElement.hidden = !budget.required;
      if (!budget.required || progress) budget.value = '';
      hint.textContent = interim ? '告知申请人评审仍在进行，不作结论或拨款承诺。' :
        value === '因超时关停' ? card.timeout_hint + ' 仅关闭本次申请。' :
        value === '暂无沟通' ? '仅记录纪要，不生成回复。' : paying ? '只记录拨款决议，不会执行付款。' :
        value === '通过评审' ? '仅通过本次评审。如需一并拨款，请勾选并填写比例或金额。' : '';
      if (ex) {
        if (paying) hint.textContent = '比例按立项总额计算。请核对委员建议和最终批准数额。';
        if (value === '通过并结项') hint.textContent = '批准全部尚未批准的余额。短回复与公开报告在工作台分别审阅。';
        if (value === '部分通过并结项') hint.textContent += ' 接受部分交付并结项，不再要求补齐其他交付。';
        if (value === '待补充说明') hint.textContent = '列明待核实的问题和补件要求，本次不作资金承诺。';
        execution.update(value);
      }
      note.required = value === '未通过评审' || !!ex && (value.startsWith('关停') ||
        ['待补充说明','部分通过并结项','回应问题'].includes(value));
      note.placeholder = note.required ? '请填写具体依据、问题或核验结果（必填）' : '仅填写已达成共识的内容';
      note.parentElement.hidden = !value || defer || interim || value === '因超时关停';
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
      for (const field of form.querySelectorAll('.host-fields :is(input,textarea,select)')) {
        if (field.tagName === 'SELECT') field.disabled = true;
        else field.readOnly = true;
      }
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
      if (note.required && !explanation) return reject(note, '请在纪要说明中填写具体依据或问题。');
      if (explanation.length > note.maxLength) return reject(note, '纪要说明最多 4000 字。');
      if (force && !force.checked) return reject(force, '请先核对未完成项，或返回讨论。');
      const fields = execution && !defer ? execution.read(reject) : {};
      if (!fields) return;
      finish({...guard, ...fields, defer, force:!!force?.checked,
        decision:defer ? '' : !ex && payout.checked ? '通过评审 + 同意拨款' : decision.value,
        budget:fields.budget??amount, note:explanation});
    };
    dialog.showModal();
    return result;
  }

  window.PanelHost = {confirm:confirmCard, scenes, sceneChoices, validFunding, portion, sync, open:() => Boolean(active?.dialog.open)};
})();
