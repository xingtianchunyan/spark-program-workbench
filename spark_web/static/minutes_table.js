/* One item per topic and review round. The server decides draft eligibility. */
(() => {
  'use strict';
  const sources = {manual:'手动纪要', host:'确认决议', async:'异步评审', carried:'沿用决议', pending:'评审中'};
  const phases = {in_progress:'进行中', pending:'待定项目', pre_review:'预审项目'};
  const isPrior = row => row.status === '此前已发布' && !!row.prior_publication;
  const headings = {in_progress:'进行中 · In-progress', pending:'待定 · Pending', pre_review:'预审项目', other:'其他纪要'};
  const phaseOf = row => {
    const phase = row.phase || row.weekly_phase;
    return phase === 'submitted' ? 'pre_review' : phase;
  };
  const amountLabel = value => /^\d+(?:\.\d+)?$/.test(value) ? value + ' USD' : value;
  const replyKeys = ['reply_matter','funding_action','milestone_id','reminder_level','notice_format','closure_scope'];
  const fundingLabels = {defer:'暂缓拨款', decline:'本期不予拨款'};
  const reminderLabels = {gentle:'普通提醒', strong:'加强提醒', final:'最终通知'};
  const noticeLabels = {short:'简短通知', report:'公开报告'};
  const scopeLabels = {project:'终止项目', funding:'终止资助'};
  function decisionLabel(row) {
    if (row.decision === '未通过评审') {
      if (row.reply_matter === 'funding' && fundingLabels[row.funding_action]) return fundingLabels[row.funding_action];
      if (row.reply_matter === 'completion') return '结项待补材料';
    }
    if (row.decision === '提醒更新' && row.reply_matter === 'progress') return '回应日常进展';
    return row.decision || (row.status === '待定论 · 需回复' ? '待定论' :
      row.status === '本周无更新' ? '—' : row.majority ? '多数' + row.majority : '未决');
  }
  function replyLabel(row) {
    return [row.milestone_id, row.reply_matter !== 'funding' && fundingLabels[row.funding_action],
      reminderLabels[row.reminder_level], scopeLabels[row.closure_scope], noticeLabels[row.notice_format]]
      .filter(Boolean).join(' · ');
  }
  function recordedReply(row) {
    const decision = row.decision || row.outcome;
    const label = decisionLabel({...row, decision});
    return [decision && label !== decision && label, replyLabel(row)].filter(Boolean).join(' · ');
  }
  const sourceLabel = row => row.status === '本周无更新' || row.reopen_required ? '' : sources[row.source];

  // Keep the server's agenda order within each column, including past rounds.
  function groups(rows) {
    const grouped = new Map(Object.keys(headings).map(key => [key, []]));
    for (const row of rows) (grouped.get(phaseOf(row)) || grouped.get('other')).push(row);
    return [...grouped].filter(([, items]) => items.length).map(([phase, items]) =>
      ({phase, title:headings[phase] + '（' + items.length + '）', rows:items}));
  }

  const combined = '通过评审 + 同意拨款';
  const execution = ['通过评审','未通过评审','提醒更新','同意拨款','暂无沟通','完成','关闭'];
  const approvals = ['通过','有条件通过','待定','拒绝'];
  function decisionOptions(phase) {
    if (phase === 'in_progress') return [...execution];
    if (phase === 'pending') return [...approvals, '暂无沟通'];
    if (phase === 'pre_review' || phase === 'submitted') return [...approvals];
    return [...approvals, ...execution];
  }

  function confirmOptions(phase, majority) {
    if (phase === 'in_progress') {
      const votes = {通过:['通过评审','同意拨款','完成'], 拒绝:['未通过评审','关闭']};
      return [...(votes[majority] || ['待定论']), '提醒更新', '暂无沟通'];
    }
    if (majority === '通过') return ['通过','有条件通过'];
    if (phase === 'pending' && (!majority || majority === '待定')) return [majority, '暂无沟通'].filter(Boolean);
    return [majority].filter(Boolean);
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function button(cls, text, action) {
    const node = el('button', cls, text);
    node.type = 'button';
    node.onclick = action;
    return node;
  }

  function showDialog(dialog, options, cancel, error, actions) {
    const content = el('div', 'wm-dialog-body'), footer = el('div', 'wm-footer');
    content.append(...dialog.children);
    footer.append(error, actions);
    dialog.append(content, footer);
    dialog.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
    dialog.onclose = () => { dialog.remove(); options.onDirty?.(false); };
    document.body.append(dialog);
    dialog.showModal();
    options.onDirty?.(true);
    return dialog;
  }

  function link(topic, text, floor) {
    const a = el('a', 'wm-link', text + ' ↗');
    a.href = 'https://talk.nervos.org/t/' + topic + (floor ? '/' + floor : '');
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    return a;
  }

  function originals(items) {
    const block = el('div', 'wm-originals');
    for (const item of items) {
      const vote = typeof voteLabel === 'function' ? voteLabel(item, '仅具体意见') : item.decision || '仅具体意见';
      const line = el('div', 'wm-opinion');
      line.append(el('strong', '', item.username), el('span', 'wm-vote', vote));
      if (item.origin_week) line.append(el('span', 'wm-meta', '沿用自 ' + item.origin_week));
      if (item.updated_at) line.append(el('span', 'wm-meta', typeof fmtDate === 'function' ? fmtDate(item.updated_at) : item.updated_at));
      if (item.note) line.append(el('div', 'wm-text', item.note));
      block.append(line);
    }
    if (!items.length) block.append(el('div', 'wm-meta', '本轮暂无委员意见'));
    return block;
  }

  function rowContext(row, record) {
    const past = record?.past_rounds?.find(item => String(item.number) === String(row.round));
    const current = !row.past_round && (!record?.round_number || String(row.round) === String(record.round_number));
    const items = current ? record?.opinions || [] : past?.items || [];
    const votes = current && record?.votes ? new Set(Object.keys(record.votes)) :
      new Set(items.map(i => i.counted_as || i.decision).filter(Boolean));
    return {record, items, past, split:votes.size > 1};
  }

  function details(row, context) {
    const {record, items, past} = context;
    const box = el('div', 'wm-detail');
    const head = el('div', 'wm-line');
    head.append(el('strong', '', row.project));
    if (/^\d+$/.test(row.topic_id)) head.append(link(row.topic_id, '打开主帖'));
    box.append(head);
    if (row.decision && row.decision !== decisionLabel(row)) box.append(el('div', 'wm-meta', '记录决议 · ' + row.decision));
    if (row.reason) box.append(el('div', 'wm-hint', row.reason));
    if (row.memo) box.append(el('div', 'wm-text', '内部备注 · ' + row.memo));
    if (row.note) box.append(el('div', 'wm-text', row.note));
    if (past) box.append(el('div', 'wm-meta', [past.ended, past.reason].filter(Boolean).join(' · ')));
    box.append(el('strong', 'wm-label', '委员原始意见（' + items.length + '）'), originals(items));
    if (!record) return box;

    // The audit trail belongs to the topic/week, not necessarily the current round.
    const history = el('details', 'wm-history');
    history.append(el('summary', '', '本周评审历史与草稿'));
    for (const warning of [record.warning, ...(record.alerts || [])]) {
      if (warning) history.append(el('div', 'wm-hint', warning));
    }
    for (const item of (record.history || []).slice().reverse()) {
      history.append(el('div', 'wm-text', [item.at, item.outcome || '待复核', recordedReply(item),
        item.budget && amountLabel(item.budget), item.summary].filter(Boolean).join(' · ')));
      if (item.opinions?.length && JSON.stringify(item.opinions) !== JSON.stringify(items)) {
        history.append(originals(item.opinions));
      }
    }
    for (const f of record.formal || []) {
      history.append(el('div', 'wm-text', [f.date, '会议决议', f.outcome, recordedReply(f), f.budget, f.note].filter(Boolean).join(' · ')));
    }
    for (const d of record.drafts || []) {
      const state = d.floor ? '已发布' : typeof draftProgress === 'function' ? draftProgress(d) : '待审阅';
      history.append(el('div', '', '回复 #' + d.number + ' · ' + state + (d.floor ? '' : ' ' + d.count + '/3')));
    }
    for (const pub of record.publications || []) {
      if (/^\d+$/.test(row.topic_id) && /^\d+$/.test(pub.floor)) {
        history.append(link(row.topic_id, '查看第 ' + pub.floor + ' 楼', pub.floor));
      }
    }
    if (history.childElementCount > 1) box.append(history);
    return box;
  }

  function validFunding(value) {
    const match = value.trim().match(/^(?:(?:\$|USD) *([0-9]{1,9}(?:\.[0-9]{1,2})?)|([0-9]{1,9}(?:\.[0-9]{1,2})?)(?: *(USD|[%％]))?)$/i);
    if (!match) return false;
    const amount = Number(match[1] || match[2]);
    return amount > 0 && (!['%', '％'].includes(match[3]) || amount <= 100);
  }

  // Editors may record the meeting's own conclusion. Verification offers only
  // majority-compatible actions. Both dialogs require an explicit payment choice.
  function decisionFields({row, phase, decision, choices, initial, budget, note, confirming = false}) {
    const selected = initial === combined ? '通过评审' : initial;
    const active = phase === 'in_progress';
    const interim = el('optgroup');
    interim.label = '阶段性回复';
    for (const item of new Set([...choices, selected].filter(Boolean))) {
      if (item === '待定论') interim.append(new Option('待定论 · 需回复', item));
      else decision.add(new Option(item, item));
    }
    if (interim.children.length) decision.append(interim);
    if (selected) decision.value = selected;
    const saved = initial ? row : {};
    const options = el('div', 'wm-reply-options');
    budget.parentElement.after(options);
    const guidance = el('div', 'wm-reply-help');
    guidance.setAttribute('aria-live', 'polite');
    options.append(guidance);
    function field(label, name, values) {
      const wrap = el('label', '', label);
      const control = el(values ? 'select' : 'input', 'wm-' + name.replaceAll('_', '-'));
      control.name = name;
      if (values) for (const [key, text] of Object.entries(values)) control.add(new Option(text, key));
      wrap.append(control);
      options.append(wrap);
      return control;
    }
    const matter = field('回复事项', 'reply_matter', {});
    const milestone = field('里程碑期次（可选）', 'milestone_id');
    milestone.placeholder = '例如 M2';
    const funding = field('拨款处理', 'funding_action', {'':'未涉及', defer:'暂缓，待补证', decline:'本期不批准'});
    const reminder = field('提醒强度', 'reminder_level', reminderLabels);
    const scope = field('终止对象', 'closure_scope', {'':'请选择终止对象', ...scopeLabels});
    const format = field('通知形式', 'notice_format', noticeLabels);
    const alsoPay = el('input', 'wm-also-pay');
    alsoPay.type = 'checkbox';
    const extra = el('label', 'wm-combine');
    extra.append(alsoPay, '同时同意拨款');
    options.append(extra);
    function reset(source) {
      alsoPay.checked = source.decision === combined;
      const matters = decision.value === '未通过评审' ?
        {milestone:'里程碑评审', funding:'仅处理拨款申请', completion:'结项待补材料'} :
        {'':'提醒提交更新', progress:'回应日常进展'};
      matter.replaceChildren(...Object.entries(matters).map(([id, name]) => new Option(name, id)));
      if (source.reply_matter) matter.value = source.reply_matter;
      milestone.value = source.milestone_id || '';
      funding.value = fundingLabels[source.funding_action] ? source.funding_action : '';
      reminder.value = source.reminder_level || 'gentle';
      scope.value = source.closure_scope || '';
      format.value = source.notice_format || 'short';
    }
    reset(saved);
    const value = () => decision.value === '通过评审' && alsoPay.checked ? combined : decision.value;
    const paying = () => [combined, '同意拨款'].includes(value());
    const budgetField = budget.parentElement;
    const originalBudget = budget.value;
    // Never silently reuse a private memo or an original grant as a payout.
    const amounts = {payment:'', other:''};
    let mode = paying() ? 'payment' : 'other';
    amounts[mode] = originalBudget;
    const label = budgetField.firstChild;
    const originalLabel = label.textContent;
    const originalHint = note.placeholder;
    const grant = confirming && !active && choices.includes('通过');
    const fundingOnly = () => decision.value === '未通过评审' && matter.value === 'funding';
    const hasFundingReason = () => !funding.parentElement.hidden && !!funding.value;
    function refresh() {
      amounts[mode] = budget.value;
      mode = paying() ? 'payment' : 'other';
      budget.value = amounts[mode];
      const passed = decision.value === '通过评审', failed = decision.value === '未通过评审';
      const prompting = decision.value === '提醒更新', closing = decision.value === '关闭';
      const tips = [];
      if (!decision.value || !execution.includes(decision.value)) {
        if (choices.includes('未通过评审')) tips.push('仅处理拨款暂缓、不批准或结项补材料，可选「未通过评审」。');
        if (choices.includes('提醒更新')) tips.push('回应日常进展可选「提醒更新」。');
      }
      if (passed && !paying() && !funding.value) tips.push('只确认验收时，拨款处理保留「未涉及」。');
      if (paying()) tips.push('仅确认本次批准的比例或金额，不代表已经付款。');
      if (prompting && matter.value === 'progress') tips.push('仅回应申请人本次更新，不催更或给出验收结论。');
      guidance.textContent = tips.join(' ');
      guidance.hidden = !tips.length;
      matter.parentElement.hidden = !failed && !prompting;
      milestone.parentElement.hidden = !passed && !(failed && matter.value === 'milestone');
      funding.parentElement.hidden = !(passed || failed) || paying();
      funding.required = fundingOnly();
      funding.options[0].textContent = funding.required ? '请选择拨款处理' : '未涉及';
      funding.options[0].disabled = funding.required;
      reminder.parentElement.hidden = !prompting || matter.value === 'progress';
      scope.parentElement.hidden = !closing;
      scope.required = closing;
      format.parentElement.hidden = !closing && decision.value !== '完成';
      extra.hidden = !passed || !!funding.value;
      options.hidden = ![...options.children].some(child => !child.hidden);
      label.textContent = paying() ? '拨款比例或美元金额' : originalLabel;
      const executionOnly = active || execution.includes(decision.value) || decision.value === '待定论';
      budgetField.hidden = !paying() && (confirming ? !grant :
        executionOnly && !!decision.value && !(decision.value === initial && originalBudget));
      budget.placeholder = paying() ? '如 40% 或 400 USD' : grant ? '请手动确认金额' : '';
      budget.required = paying() || grant;
      note.parentElement.hidden = confirming && decision.value === '待定论';
      note.required = failed || hasFundingReason();
      note.placeholder = hasFundingReason() ? (funding.value === 'defer' ?
        '必填，请说明暂缓拨款的公开原因和复核条件' : '必填，请说明本期不予拨款的公开原因') :
        failed ? '必填，请说明未通过评审的公开原因或需补充的材料' :
        decision.value === '待定论' ? '仅确认已收到申请，不承诺评审结果或拨款' : originalHint;
    }
    decision.addEventListener('change', () => {
      reset({});
      refresh();
    });
    matter.onchange = () => {
      funding.value = '';
      reminder.value = 'gentle';
      refresh();
    };
    funding.onchange = alsoPay.onchange = refresh;
    refresh();
    return error => {
      const fields = {decision:value(), budget:budgetField.hidden ? '' : budget.value.trim(),
        note:note.parentElement.hidden ? '' : note.value.trim()};
      function fail(control, message) {
        error.textContent = message;
        control.focus();
      }
      if (confirming && !fields.decision) return fail(decision, '请选择本次决议或阶段性回复。');
      if (paying() && !validFunding(fields.budget)) {
        return fail(budget, '请填写大于 0 且不超过 100% 的比例，或大于 0 的美元金额，最多两位小数。');
      }
      if (grant && (!/^[0-9]{1,9}(?:\.[0-9]{1,2})?$/.test(fields.budget) || Number(fields.budget) <= 0)) {
        return fail(budget, '请输入大于 0 的美元金额，最多两位小数。');
      }
      if (fundingOnly() && !funding.value) return fail(funding, '请选择暂缓拨款或本期不批准。');
      if (scope.required && !scope.value) return fail(scope, '请选择终止项目或终止资助。');
      if (note.required && !fields.note) return fail(note, note.placeholder + '。');
      // Only submit visible options. Explicit blanks reset previously saved choices.
      for (const key of replyKeys) if (saved[key]) fields[key] = '';
      for (const control of [matter, milestone, funding, reminder, scope, format]) {
        if (control.parentElement.hidden || !control.value.trim()) continue;
        fields[control.name] = control.value.trim();
      }
      if (fields.milestone_id) {
        const match = /^m?([1-9]\d{0,3})$/i.exec(fields.milestone_id);
        if (!match) return fail(milestone, '请填写 M1 至 M9999 之间的里程碑期次。');
        fields.milestone_id = 'M' + match[1];
      }
      if (paying()) {
        fields.funding_action = 'approve';
        fields.reply_matter = fields.decision === combined ? 'milestone' : 'funding';
      }
      if (fields.decision === '完成') fields.reply_matter = 'completion';
      if (['通过评审','未通过评审'].includes(fields.decision)) {
        if (fields.funding_action || fields.milestone_id) fields.reply_matter ||= 'milestone';
        // Keep the original compact payload when no secondary choice was made.
        else if (!saved.reply_matter && fields.reply_matter === 'milestone') delete fields.reply_matter;
      }
      return fields;
    };
  }

  function editResolution(row, options) {
    const weekly = !!options.context;
    const automatic = weekly && row.source !== 'manual';
    const memoOnly = options.memoOnly || row.reopen_required;
    const provisional = memoOnly || (automatic && !row.meeting_id);
    const phase = phaseOf(row);
    const dialog = el('dialog', 'wm-dialog wm-resolution');
    const title = options.title || '编辑周纪要';
    dialog.setAttribute('aria-label', title);
    dialog.append(el('h3', '', title));
    if (weekly) {
      const meta = [sourceLabel(row), row.status, row.majority && '多数意见为' + row.majority];
      dialog.append(el('div', 'wm-meta', meta.filter(Boolean).join(' · ')));
      if (options.context.items.length) {
        const history = el('details', 'wm-history');
        history.append(el('summary', '', '委员原始意见（' + options.context.items.length + '）'),
          originals(options.context.items));
        dialog.append(history);
      }
      if (row.source === 'carried' && row.decision) {
        dialog.append(el('div', 'wm-text', '此前决议 · ' + [row.decision, row.budget, row.note].filter(Boolean).join(' · ')));
      }
      if (!provisional && row.memo) dialog.append(el('div', 'wm-text', '会中备注 · ' + row.memo));
    }

    const fields = el('div', 'wm-edit-fields');
    function field(label, name, value, tag = 'input') {
      const wrapper = el('label', 'wm-field-' + name, label);
      const control = el(tag, 'wm-' + name);
      control.value = value || '';
      wrapper.append(control);
      fields.append(wrapper);
      return control;
    }
    const project = field('项目名称', 'project-input', row.project);
    const decision = field('决议', 'decision', '', 'select');
    const initial = provisional ? '' : row.decision || '';
    const choices = memoOnly || (automatic && row.status === '会议中') ? [] : decisionOptions(phase);
    if (!initial) decision.add(new Option(provisional ? '仅记备注，保留原状态' : '未决', ''));
    decision.disabled = !choices.length && !initial;
    const round = field('轮次', 'round', weekly && !automatic ? row.original_round : row.round);
    if (!automatic && weekly && row.round) round.placeholder = '默认第 ' + row.round + ' 轮';
    const budget = field('预算（美元）', 'budget', provisional ? row.memo_budget : row.budget);
    const note = field('决议说明 / 备注', 'note', provisional ? row.memo : row.note, 'textarea');
    if (options.suggestedNote) {
      if (note.value) dialog.append(el('div', 'wm-text', (provisional ? '已有内部备注' : '原说明') + ' · ' + note.value));
      dialog.append(el('div', 'wm-text', '请核对建议文字、金额和条件。保存前可编辑，取消会保留待确认建议。'));
      if (provisional && note.value) dialog.append(el('div', 'wm-text', '仅记备注会将新文字追加到原备注。原备注不会带入正式说明。'));
      note.value = options.suggestedNote;
    }
    const main = field('主帖链接', 'main', row.main_post_url);
    const related = field('关联帖链接', 'talk', provisional ? row.memo_talk_url : row.talk_url);
    const readFields = decisionFields({row, phase, decision, choices, initial, budget, note});
    main.readOnly = round.readOnly = automatic || !!memoOnly;
    project.readOnly = !!memoOnly;
    related.placeholder = main.placeholder = 'https://talk.nervos.org/t/…';
    const hint = el('div', 'wm-meta wm-help');
    const error = el('div', 'wm-hint');
    error.setAttribute('role', 'alert');
    const actions = el('div', 'wm-line wm-actions');
    const cancel = button('wm-cancel', '取消', () => dialog.close());
    const save = button('wm-save primary', '', async () => {
      error.textContent = '';
      if (!project.value.trim()) {
        error.textContent = '请填写项目名称。';
        project.focus();
        return;
      }
      const resolution = readFields(error);
      if (!resolution) return;
      const controls = dialog.querySelectorAll(':is(input, textarea, select, button):enabled');
      controls.forEach(control => control.disabled = true);
      try {
        await options.onSave({project:project.value.trim(), ...resolution, round:round.value.trim(),
          main_post_url:main.value.trim(), talk_url:related.value.trim()});
        dialog.close();
      } catch (err) {
        error.textContent = err.message || '保存失败，请重试。';
        controls.forEach(control => control.disabled = false);
      }
    });
    function explain() {
      save.textContent = options.saveText || (memoOnly ? '保存备注' : !automatic ? '保存修改' :
        decision.value ? '保存手动决议' : '保存备注');
      if (!weekly) return;
      if (row.reopen_required) {
        hint.textContent = '此前已发布，本周仅可保存内部备注。如需重新决议，请先在上会项目开启新一轮评审。';
        return;
      }
      if (isPrior(row)) {
        hint.textContent = '仅更新这条纪要或备注。已发布的回复不变，本周不会重复起草。';
        return;
      }
      hint.textContent = (!automatic && !options.memoOnly ? '只修改这条原始决议。' : decision.value ?
        '此项将以手动决议为准，说明将用于起草。委员原话和原评审记录会保留。' :
        '备注仅供内部查看，不确认决议，也不改变起草状态。') +
        (['已起草', '已发布'].includes(row.status) ? '已有草稿和公开回复不会更改。' : '') +
        (row.status === '会议中' ? '会中决议请由主持人确认。' : '') +
        (row.status === '待定论 · 需回复' && row.confirmable ? '如暂时没有结论，可从「核对」选择阶段性回复。' : '');
    }
    decision.onchange = explain;
    explain();
    actions.append(cancel, save);
    dialog.append(fields, hint);
    return showDialog(dialog, options, cancel, error, actions);
  }

  function confirmDialog(row, context, options) {
    const dialog = el('dialog', 'wm-dialog');
    dialog.setAttribute('aria-label', '核对周纪要');
    dialog.append(el('h3', '', '核对周纪要'), el('strong', '', row.project));
    const warning = [context.split ? '委员表态有分歧，请核对原话。' : '', row.reason].filter(Boolean).join(' ');
    if (warning) dialog.append(el('div', 'wm-hint', warning));
    dialog.append(originals(context.items));

    const phase = phaseOf(row);
    const active = phase === 'in_progress';
    const choices = confirmOptions(phase, row.majority);
    const decision = el('select', 'wm-decision');
    if (active || !row.majority) {
      const prompt = new Option(choices.includes('待定论') ? '请选择决议或阶段性回复' : '请选择决议', '');
      prompt.disabled = prompt.selected = true;
      decision.add(prompt);
    }
    const budget = el('input', 'wm-budget');
    const note = el('textarea', 'wm-note');
    note.value = row.note || '';
    note.maxLength = 4000;
    note.placeholder = active ? '请记录可公开的评审意见' : '仅记录已达成共识的理由和条件';
    function field(container, title, input) {
      const label = el('label', '', title);
      label.append(input);
      container.append(label);
    }
    const fields = el('div', 'wm-fields');
    field(fields, '决议', decision);
    if (!active) budget.inputMode = 'decimal';
    budget.value = active ? '' : row.budget || '';
    field(fields, '批准金额（美元）', budget);
    dialog.append(fields);
    field(dialog, '决议说明', note);
    const initial = !active && choices.includes(row.decision) ? row.decision : '';
    const readFields = decisionFields({row, phase, decision, choices, initial, budget, note, confirming:true});
    if (active) dialog.append(el('div', 'wm-meta', choices.includes('待定论') ?
      '尚无明确多数，可选择「待定论 · 需回复」先回复申请人。已有会议结论时，请从「编辑」记录手动决议。' :
      '多数表态为「' + row.majority + '」。仅列出与表态相符的决议及沟通选项。'));
    const error = el('div', 'wm-hint');
    error.setAttribute('role', 'alert');
    const actions = el('div', 'wm-line wm-actions');
    const cancel = button('wm-cancel', '取消', () => dialog.close());
    const save = button('wm-save primary', '确认决议', async () => {
      error.textContent = '';
      const fields = readFields(error);
      if (!fields) return;
      const controls = dialog.querySelectorAll('button, input, select, textarea');
      controls.forEach(control => control.disabled = true);
      try {
        await options.onConfirm(row, fields);
        dialog.close();
      } catch (err) {
        error.textContent = err.message || '确认失败，请重试。';
        controls.forEach(control => control.disabled = false);
      }
    });
    decision.onchange = () => { save.textContent = decision.value === '待定论' ? '确认阶段性回复' : '确认决议'; };
    if (!choices.includes('待定论') && options.canSuggest !== false && options.onSuggest && context.items.some(i => i.note)) {
      const preview = el('div', 'wm-preview');
      preview.hidden = true;
      const suggest = button('wm-suggest', 'AI 整理建议', async () => {
        error.textContent = '';
        preview.hidden = true;
        suggest.disabled = save.disabled = true;
        suggest.textContent = '整理中…';
        try {
          const text = await options.onSuggest(row);
          if (!dialog.open) return;
          if (!text?.trim()) throw new Error('未生成建议，请手动填写。');
          const adopt = button('wm-adopt', '采用建议', () => {
            note.value = text;
            preview.hidden = true;
            note.focus();
          });
          preview.replaceChildren(el('strong', '', '建议预览 · 请核对金额、条件和分歧'), el('div', 'wm-text', text), adopt);
          preview.hidden = false;
        } catch (err) {
          error.textContent = err.message || '整理失败，请手动填写。';
        } finally {
          suggest.disabled = save.disabled = false;
          suggest.textContent = 'AI 整理建议';
        }
      });
      const line = el('div', 'wm-line');
      line.append(suggest, el('span', 'wm-meta', '将发送委员意见给 AI，可能产生费用。仅建议说明文字。'));
      dialog.append(line, preview);
    }
    actions.append(cancel, save);
    // No form submission: Enter while editing the budget must not confirm the decision.
    return showDialog(dialog, options, cancel, error, actions);
  }

  function render(container, week, records, options) {
    const open = new Map([...container.querySelectorAll('.wm-row.is-open')].map(node =>
      [node.dataset.key, node.querySelector('.wm-history')?.open]));
    const index = new Map(records.filter(record => record.week === week.week).map(record => [String(record.topic_id), record]));
    const current = [], prior = [];
    for (const row of week.rows) (isPrior(row) ? prior : current).push(row);
    const main = table(current, index, options, open);
    if (!prior.length) return container.replaceChildren(main);
    const previous = container.querySelector('.wm-prior');
    const archive = el('details', 'wm-prior');
    archive.dataset.week = week.week;
    archive.open = previous?.dataset.week === week.week && previous.open;
    archive.append(el('summary', '', '此前已发布的补录与备注（' + prior.length + '）'),
      table(prior, index, options, open));
    container.replaceChildren(main, archive);
  }

  function table(rows, index, options, open) {
    const list = el('div', 'wm-list');
    const header = el('div', 'wm-grid wm-head');
    for (const label of ['', '项目 · 委员意见', '决议 / 金额', '决议说明', '起草状态', '操作']) {
      header.append(el('span', '', label));
    }
    if (rows.length) list.append(header);
    else list.append(el('div', 'wm-empty', '本周暂无评审或决议。'));

    for (const group of groups(rows)) {
      const heading = el('h4', 'wm-phase', group.title);
      heading.dataset.phase = group.phase;
      list.append(heading);
      for (const row of group.rows) appendRow(row);
    }
    return list;

    function appendRow(row) {
      const context = rowContext(row, index.get(String(row.topic_id)));
      const prior = isPrior(row) && row.prior_publication;
      const result = !prior && options.results.get(row.key);
      const article = el('article', 'wm-row');
      article.dataset.key = row.key;
      const grid = el('div', 'wm-grid');
      const select = el('input', 'wm-select');
      select.type = 'checkbox';
      select.dataset.key = row.key;
      select.setAttribute('aria-label', '勾选起草 · ' + row.project);
      const eligible = !prior && options.canDraft && row.selectable && result?.status !== 'success';
      const busy = options.busy || result?.status === 'working';
      select.disabled = busy || !eligible;
      select.checked = eligible && options.selected.has(row.key);
      if (row.reason) select.title = row.reason;
      select.onchange = () => options.onSelect(row, select.checked);

      const project = el('div', 'wm-project');
      const title = button('wm-toggle', null, () => expand(!article.classList.contains('is-open')));
      title.append(el('span', '', row.project || '未命名项目'));
      title.title = '查看委员原始意见和历史 · ' + row.project;
      const round = /^\d+$/.test(row.round) ? '第 ' + row.round + ' 轮' : row.round;
      const meta = [phases[phaseOf(row)], round,
        row.past_round ? '历史轮次' : sourceLabel(row), context.items.length + ' 条意见'];
      project.append(title, el('div', 'wm-meta', meta.filter(Boolean).join(' · ')));
      const decision = el('div', 'wm-choice');
      decision.append(el('strong', '', decisionLabel(row)));
      const reply = replyLabel(row);
      if (reply) decision.append(el('span', 'wm-meta', reply));
      if (row.budget) decision.append(el('span', 'wm-money', amountLabel(row.budget)));
      else if (row.confirmable && row.phase !== 'in_progress' && row.majority === '通过') {
        decision.append(el('span', 'wm-hint', '待核金额'));
      }
      if (context.split) decision.append(el('span', 'wm-hint', '表态有分歧'));
      const summary = [row.note, row.memo && '备注 · ' + row.memo].filter(Boolean).join(' / ') || row.reason;
      const note = el('div', 'wm-summary', summary || '—');
      note.title = summary || '';
      const status = el('div', 'wm-state');
      const progress = {working:'起草中', success:'已起草', error:'起草失败'}[result?.status];
      const color = result?.status === 'error' ? 'wm-hint' : row.selectable ? 'wm-ready' :
        row.confirmable || row.needs_reply ? 'wm-hint' : '';
      status.append(el('strong', color, progress || row.status));
      if (prior && /^\d+$/.test(row.topic_id) && /^\d+$/.test(prior.floor)) {
        const reply = link(row.topic_id, '第 ' + prior.floor + ' 楼', prior.floor);
        reply.title = '查看 ' + prior.reply_week + ' 当周的公开回复';
        status.append(reply);
      }
      if (row.reason) status.title = row.reason;
      if (result?.message) status.append(el('div', result.status === 'success' ? 'wm-ready' : 'wm-hint', result.message));
      const action = el('div', 'wm-action');
      if (row.source === 'manual' ? options.canManage : options.canEdit) {
        const edit = button('wm-edit', '编辑', () => editResolution(row, {
          context, onDirty:options.onDirty, onSave:fields => options.onEdit(row, fields)
        }));
        edit.setAttribute('aria-haspopup', 'dialog');
        edit.title = '编辑纪要 · ' + row.project;
        action.append(edit);
      }
      if (options.canEdit && row.meeting_id && 'memo' in row && !row.reopen_required) {
        action.append(button('wm-edit-memo', '备注', () => editResolution(row, {
          context, title:'编辑内部备注', memoOnly:true, saveText:'保存备注', onDirty:options.onDirty,
          onSave:fields => options.onEdit(row, {...fields, memo_only:true})
        })));
      }
      if (!prior && options.canEdit && row.confirmable && !row.reopen_required) {
        action.append(button('wm-confirm', '核对', () => confirmDialog(row, context, options)));
      }
      for (const control of action.children) control.disabled = busy;
      grid.append(select, project, decision, note, status, action);
      article.append(grid);
      function expand(show, historyOpen = false) {
        title.setAttribute('aria-expanded', String(show));
        article.classList.toggle('is-open', show);
        if (show) {
          article.append(details(row, context));
          if (historyOpen) article.querySelector('.wm-history')?.setAttribute('open', '');
        }
        else article.querySelector('.wm-detail')?.remove();
      }
      expand(open.has(row.key), open.get(row.key));
      list.append(article);
    }
  }

  window.MinutesTable = {render, editResolution, isPrior, groups, decisionOptions, confirmOptions, validFunding,
    decisionLabel, replyLabel, recordedReply, replyKeys};
})();
