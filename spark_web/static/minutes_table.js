/* One item per topic and review round. The server decides draft eligibility. */
(() => {
  'use strict';
  const sources = {manual:'手动纪要', host:'确认决议', async:'异步评审', carried:'沿用决议', pending:'评审中'};
  const phases = {in_progress:'进行中', pending:'待定项目', pre_review:'预审项目'};
  const isPrior = row => row.status === '此前已发布' && !!row.prior_publication;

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
      history.append(el('div', 'wm-text', [item.at, item.outcome || '待复核', item.budget && item.budget+' USD', item.summary].filter(Boolean).join(' · ')));
      if (item.opinions?.length && JSON.stringify(item.opinions) !== JSON.stringify(items)) {
        history.append(originals(item.opinions));
      }
    }
    for (const f of record.formal || []) {
      history.append(el('div', 'wm-text', [f.date, '会议决议', f.outcome, f.budget, f.note].filter(Boolean).join(' · ')));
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

  function editResolution(row, options) {
    const weekly = !!options.context;
    const automatic = weekly && row.source !== 'manual';
    const provisional = options.memoOnly || (automatic && !row.meeting_id);
    const dialog = el('dialog', 'wm-dialog wm-resolution');
    const title = options.title || '编辑周纪要';
    dialog.setAttribute('aria-label', title);
    dialog.append(el('h3', '', title));
    if (weekly) {
      const meta = [sources[row.source], row.status, row.majority && '多数意见为' + row.majority];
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
    const choices = typeof DECISIONS === 'undefined' ? ['通过','有条件通过','待定','拒绝','反馈','关闭','完成'] : DECISIONS;
    if (!initial) decision.add(new Option(provisional ? '仅记备注，保留原状态' : '未决', ''));
    if (!options.memoOnly && (!automatic || row.status !== '会议中')) {
      for (const item of new Set([...choices, initial].filter(Boolean))) decision.add(new Option(item, item));
    }
    decision.value = initial;
    const round = field('轮次', 'round', weekly && !automatic ? row.original_round : row.round);
    if (!automatic && weekly && row.round) round.placeholder = '默认第 ' + row.round + ' 轮';
    const budget = field('预算（美元）', 'budget', provisional ? row.memo_budget : row.budget);
    const note = field('决议说明 / 备注', 'note', provisional ? row.memo : row.note, 'textarea');
    const main = field('主帖链接', 'main', row.main_post_url);
    const related = field('关联帖链接', 'talk', provisional ? row.memo_talk_url : row.talk_url);
    main.readOnly = round.readOnly = automatic || !!options.memoOnly;
    project.readOnly = !!options.memoOnly;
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
      const controls = dialog.querySelectorAll('input, textarea, select, button');
      controls.forEach(control => control.disabled = true);
      try {
        await options.onSave({project:project.value.trim(), decision:decision.value, round:round.value.trim(),
          budget:budget.value.trim(), note:note.value.trim(), main_post_url:main.value.trim(), talk_url:related.value.trim()});
        dialog.close();
      } catch (err) {
        error.textContent = err.message || '保存失败，请重试。';
        controls.forEach(control => control.disabled = false);
      }
    });
    function explain() {
      save.textContent = options.saveText || (!automatic ? '保存修改' : decision.value ? '保存手动决议' : '保存备注');
      if (!weekly) return;
      if (isPrior(row)) {
        hint.textContent = '仅更新这条纪要或备注。已发布的回复不变，本周不会重复起草。';
        return;
      }
      hint.textContent = (!automatic && !options.memoOnly ? '只修改这条原始决议。' : decision.value ?
        '此项将以手动决议为准，说明将用于起草。委员原话和原评审记录会保留。' :
        '备注仅供内部查看，不确认决议，也不改变起草状态。') +
        (['已起草', '已发布'].includes(row.status) ? '已有草稿和公开回复不会更改。' : '') +
        (row.status === '会议中' ? '会中决议请由主持人确认。' : '');
    }
    decision.onchange = explain;
    explain();
    actions.append(cancel, save);
    dialog.append(fields, hint, error, actions);
    dialog.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
    dialog.onclose = () => { dialog.remove(); options.onDirty?.(false); };
    document.body.append(dialog);
    dialog.showModal();
    options.onDirty?.(true);
    return dialog;
  }

  function confirmDialog(row, context, options) {
    const dialog = el('dialog', 'wm-dialog');
    dialog.setAttribute('aria-label', '核对周纪要');
    dialog.append(el('h3', '', '核对周纪要'), el('strong', '', row.project));
    const warning = [context.split ? '委员表态有分歧，请核对原话。' : '', row.reason].filter(Boolean).join(' ');
    if (warning) dialog.append(el('div', 'wm-hint', warning));
    dialog.append(originals(context.items));

    const active = row.phase === 'in_progress';
    const grant = !active && row.majority === '通过';
    const choices = active ? ['反馈', {通过:'完成', 拒绝:'关闭'}[row.majority]].filter(Boolean)
      : grant ? ['通过', '有条件通过'] : [row.majority];
    const decision = el('select', 'wm-decision');
    for (const value of choices) decision.add(new Option(value, value));
    if (choices.includes(row.decision)) decision.value = row.decision;
    const budget = el('input', 'wm-budget');
    const note = el('textarea', 'wm-note');
    note.value = row.note || '';
    note.maxLength = 4000;
    note.placeholder = active ? '请记录进展反馈，本轮不回复可填「暂无沟通」' : '仅记录已达成共识的理由和条件';
    function field(container, title, input) {
      const label = el('label', '', title);
      label.append(input);
      container.append(label);
    }
    const fields = el('div', 'wm-fields');
    field(fields, '决议', decision);
    if (grant) {
      budget.inputMode = 'decimal';
      budget.placeholder = '请手动确认金额';
      budget.value = row.budget || '';
      field(fields, '批准金额（美元）', budget);
    }
    dialog.append(fields);
    field(dialog, '决议说明', note);
    const error = el('div', 'wm-hint');
    error.setAttribute('role', 'alert');
    const actions = el('div', 'wm-line wm-actions');
    const cancel = button('wm-cancel', '取消', () => dialog.close());
    const save = button('wm-save primary', '确认决议', async () => {
      error.textContent = '';
      const fields = {decision:decision.value, note:note.value.trim(), budget:budget.value.trim()};
      if (grant && (!/^[0-9]{1,9}(?:\.[0-9]{1,2})?$/.test(fields.budget) || Number(fields.budget) <= 0)) {
        error.textContent = '请输入大于 0 的美元金额，最多两位小数。';
        budget.focus();
        return;
      }
      if (active && !fields.note) {
        error.textContent = '请填写进展反馈或结论。';
        note.focus();
        return;
      }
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
    if (options.canSuggest !== false && options.onSuggest && context.items.some(i => i.note)) {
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
    dialog.append(error, actions);
    // No form submission: Enter while editing the budget must not confirm the decision.
    dialog.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
    dialog.onclose = () => { dialog.remove(); options.onDirty(false); };
    document.body.append(dialog);
    dialog.showModal();
    options.onDirty(true);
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

    for (const row of rows) {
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
      const meta = [phases[row.phase], round,
        row.past_round ? '历史轮次' : sources[row.source], context.items.length + ' 条意见'];
      project.append(title, el('div', 'wm-meta', meta.filter(Boolean).join(' · ')));
      const decision = el('div', 'wm-choice');
      decision.append(el('strong', '', row.decision || (row.majority ? '多数' + row.majority : '未决')));
      if (row.budget) decision.append(el('span', 'wm-money', /^\d+(?:\.\d+)?$/.test(row.budget) ? row.budget + ' USD' : row.budget));
      else if (row.confirmable && row.phase !== 'in_progress' && row.majority === '通过') {
        decision.append(el('span', 'wm-hint', '待核金额'));
      }
      if (context.split) decision.append(el('span', 'wm-hint', '表态有分歧'));
      const summary = [row.note, row.memo && '备注 · ' + row.memo].filter(Boolean).join(' / ') || row.reason;
      const note = el('div', 'wm-summary', summary || '—');
      note.title = summary || '';
      const status = el('div', 'wm-state');
      const progress = {working:'起草中', success:'已起草', error:'起草失败'}[result?.status];
      const color = result?.status === 'error' ? 'wm-hint' : row.selectable ? 'wm-ready' : row.confirmable ? 'wm-hint' : '';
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
      if (options.canEdit && row.meeting_id && 'memo' in row) {
        action.append(button('wm-edit-memo', '备注', () => editResolution(row, {
          context, title:'编辑内部备注', memoOnly:true, saveText:'保存备注', onDirty:options.onDirty,
          onSave:fields => options.onEdit(row, {...fields, memo_only:true})
        })));
      }
      if (!prior && options.canEdit && row.confirmable) {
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
    return list;
  }

  window.MinutesTable = {render, editResolution, isPrior};
})();
