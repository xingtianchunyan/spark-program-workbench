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
  const sceneNames = {progress:'日常项目跟进', milestone:'阶段性交付评审', final:'最终交付评审'};
  const grantKeys = ['grant_usd','grant_ckb','paid_ckb','reserved_ckb','grant_source'];
  const settlementKeys = ['settlement_status','settlement_ckb','settlement_tx'];
  const caseKeys = ['request_floor','request_summary','checklist','follow_up','internal_note'];
  const replyKeys = ['reply_matter','funding_action','milestone_id','reminder_level','notice_format','closure_scope',
    'review_scene',...caseKeys,...grantKeys,...settlementKeys,'settlement_basis','settlement_input','settlement_condition','payout_ckb','resubmission'];
  const resubmissionLabels = {unspecified:'未说明，不邀请', allow:'允许邀请重提', deny:'明确不邀请重提'};
  const fundingLabels = {defer:'暂缓拨款', decline:'本期不予拨款'};
  const reminderLabels = {gentle:'普通提醒', strong:'加强提醒', final:'最终通知'};
  const noticeLabels = {short:'简短通知', report:'公开报告'};
  const scopeLabels = {project:'终止项目', funding:'终止资助'};
  const isCompletion = outcome => ['通过并结项', '部分通过并结项'].includes(outcome);
  const isFinalCompletion = row => row.review_scene==='final' && isCompletion(row.decision || row.outcome);
  const completionLabels = {short:'结项短回复', report:'正式结项报告'};
  function paymentReceipt(row) {
    const receipt=row.settlement_receipt;
    if (isFinalCompletion(row) &&
        receipt?.amount && /^0x[a-f0-9]{64}$/i.test(receipt.tx_hash)) return receipt;
  }
  function decisionLabel(row) {
    if (row.decision === '未通过评审') {
      if (row.reply_matter === 'funding' && fundingLabels[row.funding_action]) return fundingLabels[row.funding_action];
      if (row.reply_matter === 'completion') return '结项待补材料';
    }
    if (row.decision === '提醒更新' && row.reply_matter === 'progress') return '回应日常进展';
    if (row.first_notices?.length && row.status === '无需回复' && !row.decision && !row.majority) return '未决';
    if (row.terminal_stage || (!row.decision && ['无需回复','已暂缓'].includes(row.status))) return row.status;
    return row.decision || (row.status === '待定论 · 需回复' ? '待定论' :
      row.status === '本周无更新' ? '—' : row.majority ? '多数' + row.majority : '未决');
  }
  function replyLabel(row, draftFormat='short') {
    if ((row.decision || row.outcome) === '拒绝') {
      return resubmissionLabels[row.resubmission] || '重提许可未单列，请核对原说明';
    }
    if (row.review_scene) {
      const complete = isFinalCompletion(row);
      const receipt = paymentReceipt(row);
      const pay = {defer:'暂缓决定', all:'批准全部尾款', stop:'不再拨款', approve:complete?'批准部分尾款':'批准拨款'};
      const amount = receipt?.amount || row.payout_ckb;
      return [row.milestone_id, row.reminder_level === 'first' ? '首次更新提醒' : reminderLabels[row.reminder_level],
        receipt ? '尾款已付' : complete && amount==='0' ? '无新增尾款' : pay[row.funding_action],
        amount && amount!=='0' && amount + ' CKB',
        complete ? completionLabels[draftFormat] : noticeLabels[row.notice_format]].filter(Boolean).join(' · ');
    }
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
    if (phase === 'pending') return [...approvals, '因超时关停', '暂无沟通'];
    if (phase === 'pre_review' || phase === 'submitted') return [...approvals];
    return [...approvals, ...execution];
  }

  function confirmOptions(phase, majority, review, timeout=false) {
    if (phase === 'in_progress') {
      if (review?.scene && review.choices?.length && !approvals.includes(majority)) {
        const allowed = review.choices.filter(v => v === majority ||
          !majority && review.scene === 'progress' && ['肯定与鼓励','提醒更新','回应问题','暂无沟通'].includes(v));
        return majority ? allowed : ['待定论', ...allowed];
      }
      const votes = {通过:['通过评审','同意拨款','完成'], 拒绝:['未通过评审','关闭']};
      return [...(votes[majority] || ['待定论']), '提醒更新', '暂无沟通'];
    }
    if (majority === '通过') return ['通过','有条件通过'];
    if (phase === 'pending' && (!majority || majority === '待定'))
      return [majority, '暂无沟通', timeout && '因超时关停'].filter(Boolean);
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
    if (typeof handleMiTalkLink === 'function') a.onclick=handleMiTalkLink;
    return a;
  }

  function firstNoticeLine(topic, notice) {
    const floor = TalkBrief.number(notice.floor);
    const line = el('div', 'wm-meta wm-first-notice');
    if (!floor) {
      line.textContent = '首款通知已起草';
      return line;
    }
    // Group only the integer digits. A float conversion could round CKB amounts.
    const amount = String(notice.amount || '').replace(/^\d+/, digits =>
      digits.replace(/\B(?=(\d{3})+(?!\d))/g, ','));
    line.append(notice.conflict ? '首款通知已发布 · 金额待核' :
      ['首款已发放', notice.percent && notice.percent + '%',
      amount && amount + ' ' + notice.currency].filter(Boolean).join(' · '));
    if (TalkBrief.number(topic)) line.append(link(topic, '查看通知 #' + floor, floor));
    return line;
  }

  // Keep warnings and non-post material intact. A floor is only meaningful
  // within its own topic, including in the detached meeting window.
  function withReferences(text, topic, cls, ownFloor) {
    const line=el('div',cls);
    for (const part of TalkBrief.references(text,topic)) {
      line.append(part.floor && part.floor!==ownFloor && TalkBrief.number(topic)
        ? link(topic,part.text.startsWith('https:') ? '#'+part.floor : part.text,part.floor)
        : part.text);
    }
    return line;
  }

  function sourceLines(parent, topic, rows) {
    for (const {floor,label,text,url} of rows) {
      if (url) {
        const external=el('a','wm-link',label+' · '+text+' ↗');
        external.href=url;
        external.target='_blank';
        external.rel='noopener noreferrer';
        const row=el('div','wm-source');
        row.append(external);
        parent.append(row);
        continue;
      }
      const line=withReferences(text,topic,'wm-source',floor);
      if (label) line.prepend(el('span','wm-meta',label),text?' · ':'');
      if (floor) {
        const title='#'+floor;
        line.dataset.floor=floor;
        line.prepend(TalkBrief.number(topic)?link(topic,title,floor):title,' ');
      }
      parent.append(line);
    }
  }

  // The editor and the read-only cards share the same evidence snapshot.
  // Render recorded amounts verbatim, without reading or updating form fields.
  function evidenceSections(parent, info, topic) {
    const {funds,materials,originals,notes}=TalkBrief.evidenceSections(info,topic);
    function section(key,title) {
      const group=el('section','wm-evidence');
      group.dataset.evidenceSection=key;
      group.append(el('h4','',title));
      parent.append(group);
      return group;
    }
    const amount=(value,label,unit='CKB')=>value || value===0 ? label+value+' '+unit : '';
    const grant=[amount(info.grant_usd,'','USD'),amount(info.grant_ckb,'')].filter(Boolean);
    const receipt=paymentReceipt(info);
    const paid=[
      amount(info.paid_ckb,receipt?'尾款前实付 ':'实付 '),
      amount(info.reserved_ckb,'已批未付 '),
      amount(receipt?.amount,'本次实付 ')
    ].filter(Boolean).join(' · ');
    if (funds.length || grant.length || paid) {
      const group=section('funds','资金与批准依据');
      const label=grant.length===2?'立项总额':'立项总额待核对';
      group.append(el('div','wm-text',[label,...grant].join(' · ')));
      if (paid) group.append(el('div','wm-text',paid));
      const check=TalkBrief.receiptCheck(info,funds);
      if (check) group.append(el('div','wm-meta',check));
      sourceLines(group,topic,funds);
    }
    if (materials.length) sourceLines(section('materials','申请人提交材料'),topic,materials);
    if (originals.length || notes.length) {
      const group=section('originals','原提案与跟进要求');
      sourceLines(group,topic,originals);
      sourceLines(group,topic,notes);
    }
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
    if (row.internal_note) box.append(el('div', 'wm-text', '内部备注 · ' + row.internal_note));
    if (row.review_scene || row.execution) {
      // The minutes status and a saved decision can differ from today's review target.
      const info={...row.execution,...row,scene:row.review_scene || row.execution?.scene,reason:row.execution?.reason};
      if (Array.isArray(row.execution?.review_items)) {
        const current=row.execution;
        if ((row.request_floor && row.request_floor!==current.request_floor) ||
            (row.request_summary && ![current.request_summary,current.primary_summary].includes(row.request_summary))) {
          sourceLines(box,row.topic_id,TalkBrief.groups([
            {floor:row.request_floor,label:'决议记录',text:row.request_summary,keep:true}
          ],row.topic_id));
        }
        info.request_floor=current.request_floor;
        info.request_summary=current.request_summary;
      }
      box.append(reviewCard(info,row.topic_id));
    }
    if (past) box.append(el('div', 'wm-meta', [past.ended, past.reason].filter(Boolean).join(' · ')));
    box.append(el('strong', 'wm-label', '委员原始意见（' + items.length + '）'), originals(items));
    if (!record) return box;

    // The audit trail belongs to the topic/week, not necessarily the current round.
    const history = el('details', 'wm-history');
    history.dataset.section='history';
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
      const label = d.first_notice ? '首款通知' : d.standalone ? '独立回复' : completionLabels[d.notice_format] || '回复';
      const plan=d.publish_on?' · 计划 '+d.publish_on:'';
      history.append(el('div', '', label + ' #' + d.number + ' · ' + state + (d.floor ? '' : ' ' + d.count + '/3')+plan));
    }
    for (const pub of record.publications || []) {
      if (/^\d+$/.test(row.topic_id) && /^\d+$/.test(pub.floor)) {
        const when=pub.date&&typeof fmtDate==='function'?fmtDate(pub.date):pub.date;
        if(when)history.append(el('span','wm-meta','实际发帖 '+when+(pub.reply_week?' · 所属评审期 '+pub.reply_week+' 起 ':' ')));
        history.append(link(row.topic_id, (pub.standalone && !pub.first_notice ? '独立回复 · ' : '') + '查看第 ' + pub.floor + ' 楼', pub.floor));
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

  // Shared public projection. The service interprets clocks, partial dates and week boundaries.
  function agreementCard(agreement, topic) {
    if (!agreement) return null;
    const box=el('div','update-agreement'), heading=el('div','agreement-heading');
    const tone=agreement.status==='confirmed'?'verified':agreement.status==='conflict'?'conflict':'pending';
    heading.append(el('strong','','更新约定'),el('span','tag '+tone,agreement.status_label||'待核对'));
    box.append(heading);
    const facts=el('div','agreement-facts');
    function fact(label,value,highlight=false) {
      if (!value) return;
      const line=el('div');
      line.append(el('span','',label),el(highlight?'strong':'span','',value));
      facts.append(line);
    }
    fact('原约定',agreement.original);
    fact('原时区',agreement.timezone);
    fact('北京时间',agreement.beijing,true);
    fact('首次更新',agreement.first_due);
    if (facts.childElementCount) box.append(facts);
    if (agreement.notice) box.append(el('div','agreement-notice',agreement.notice));
    const sim=agreement.simulation||{}, simulation=el('div','agreement-simulation');
    simulation.append(el('strong','','只读模拟 · 北京时间 · 不自动发送'));
    const dates=el('div','agreement-dates');
    for (const [label,value] of [['应更新',sim.due],['模拟提醒',sim.remind_at]]) {
      const item=el('span','',label+' ');
      item.append(el('b','',value||'待核对'));
      dates.append(item);
    }
    simulation.append(dates);
    const context=[sim.last_update&&'上次更新 '+sim.last_update,sim.period&&'报告期末 '+sim.period,
      Number.isInteger(sim.grace_days)&&'宽限 '+sim.grace_days+' 天',sim.as_of&&'模拟截至 '+sim.as_of]
      .filter(Boolean).join(' · ');
    if (context) simulation.append(el('div','muted',context));
    if (sim.note) simulation.append(el('div','agreement-notice',sim.note));
    simulation.append(el('div','muted','仅供核对，不改变已有执行跟进设置。'));
    box.append(simulation);
    const sources=el('div','agreement-evidence');
    const valid=n=>['number','string'].includes(typeof n)&&/^[1-9]\d*$/.test(String(n))&&Number.isSafeInteger(Number(n));
    for (const item of agreement.evidence||[]) {
      const line=el('div');
      if (valid(topic)&&valid(item.post_number)) {
        const link=el('a','','#'+item.post_number);
        link.href='https://talk.nervos.org/t/'+topic+'/'+item.post_number;
        link.target='_blank';
        link.rel='noreferrer noopener';
        line.append(link,' ');
      }
      line.append([item.selected&&'已选依据',item.label,item.summary!==item.label&&item.summary].filter(Boolean).join(' · '));
      if (line.textContent) sources.append(line);
    }
    if (sources.childElementCount) box.append(sources);
    return box;
  }

  function refreshAgreement(pane, agreement, topic) {
    const slot=pane.querySelector('.mi-agreement-slot');
    if (!slot||pane.dataset.topic!==String(topic)) return;
    const card=agreementCard(agreement,topic);
    slot.dataset.revision=String(Number(slot.dataset.revision||0)+1);
    slot.replaceChildren();
    slot.hidden=!card;
    if (card) {
      slot.append(card);
      pane.querySelector('.execution-legacy-dates')?.remove();
    }
  }

  const reviewKinds={payment:'拨款申请',review:'评审申请',question:'追问',progress:'进度更新',supplement:'补充材料'};
  const legacyKinds={milestone:'评审或拨款',final:'最终评审或尾款',progress:'提问或跟进'};
  const reviewStates={open:'待处理',waiting:'等补充',acknowledged:'已阶段回复'};
  const kindLabel=item=>Object.hasOwn(reviewKinds,item.kind)?reviewKinds[item.kind]:
    Object.hasOwn(legacyKinds,item.scene)?legacyKinds[item.scene]:'相关帖子';

  function reviewPosts(panel,info,topic,items,primary) {
    const number=TalkBrief.number;
    const jump=(floor,label='#'+floor)=>number(topic)?link(topic,label,floor):label;
    if (primary) {
      const focus=el('div','wm-line execution-focus');
      focus.append(el('strong','','本轮事项'),jump(primary.floor),el('strong','',kindLabel(primary)));
      if (info.reason) focus.append(withReferences(info.reason,topic,'wm-meta'));
      panel.append(focus);
    }
    const active=[], handled=[], reference=[];
    for (const item of items) {
      if (item.status==='handled') handled.push(item);
      else if (item.status==='reference' && item!==primary) reference.push(item);
      else active.push(item);
    }
    function group(rows,key,label) {
      if (!rows.length) return;
      const list=el(label?'details':'div','execution-posts');
      list.dataset.section=key;
      if (label) list.append(el('summary','',label+'（'+rows.length+'）'));
      for (const item of rows) {
        const line=el('div','wm-source execution-post');
        const heading=el('div','execution-post-heading');
        if (item.floor) heading.append(jump(item.floor));
        heading.append(el('strong','',kindLabel(item)));
        const state=Object.hasOwn(reviewStates,item.status)?reviewStates[item.status]:'';
        const status=[state,item.resolution].filter(Boolean).join(' · ');
        if (status) heading.append(el('span','wm-meta',status));
        const refs=new Map();
        for (const [key,label] of [['origin_floor','原帖'],['reply_floor','回复'],['payment_floor','拨款']]) {
          if (!['number','string'].includes(typeof item[key])) continue;
          const floor=number(item[key]);
          if (floor && floor!==item.floor) refs.set(floor,refs.has(floor)?refs.get(floor)+'及'+label:label);
        }
        for (const [floor,label] of refs) heading.append(jump(floor,label+' #'+floor));
        line.append(heading);
        if (item.text) line.append(withReferences(item.text,topic,'execution-excerpt'));
        list.append(line);
      }
      panel.append(list);
    }
    group(active,'active');
    group(handled,'handled','已处理');
    group(reference,'reference','参考记录');
  }

  // The meeting card is rebuilt when opinions refresh. Never transfer an open
  // disclosure to a different section just because their positions changed.
  function openSections(node) {
    return new Set([...node.querySelectorAll('details[open][data-section]')].map(d=>d.dataset.section));
  }

  function restoreSections(open,card) {
    if (!open) return;
    for (const section of card.querySelectorAll('details[data-section]')) {
      section.open=open.has(section.dataset.section);
    }
  }

  function reviewCard(info, topic, onSettings, agreementSlot, previous) {
    const panel = el('div','execution-card');
    const items=TalkBrief.reviewItems(info,topic);
    const primary=items.find(r=>r.floor && r.floor===TalkBrief.number(info.request_floor) && r.status!=='handled');
    const line = el('div', 'wm-line');
    line.append(el('strong', '', sceneNames[info.scene] || '执行中项目'));
    if (info.manual) line.append(el('span','wm-meta',globalThis.SparkMeeting?.locked()?'主持人已指定':'已手动指定'));
    if (!primary && info.reason) line.append(el('span','wm-meta',info.reason));
    if (onSettings) line.append(button('execution-settings', '跟进规则', onSettings));
    panel.append(line);
    reviewPosts(panel,info,topic,items,primary);
    if (info.recommendation) panel.append(withReferences('建议 · ' + info.recommendation,topic,'wm-ready'));
    if (info.warning) panel.append(withReferences(info.warning,topic,'wm-hint'));
    const agreement=agreementSlot?agreementSlot.firstElementChild:agreementCard(info.update_agreement,topic);
    if (agreement&&!agreementSlot) panel.append(agreement);
    const more = el('details');
    more.dataset.section='evidence';
    more.append(el('summary','','查看依据与资金'));
    evidenceSections(more,info,topic);
    if (!more.querySelector('[data-evidence-section="funds"]')) more.append(el('div','wm-meta','立项总额待核对'));
    if (info.start_date) more.append(withReferences((info.start_basis||'开始')+' '+info.start_date,topic,'wm-text'));
    const dates=[info.last_update && '上次更新 ' + info.last_update,
      info.due_date && '应更新 ' + info.due_date].filter(Boolean).join(' · ');
    if (!agreement&&dates) more.append(withReferences(dates,topic,'wm-text execution-legacy-dates'));
    panel.append(more);
    if (previous) restoreSections(openSections(previous),panel);
    return panel;
  }

  function units(value,places) {
    if (!/^\d{1,21}(?:\.\d{1,8})?$/.test(value)) return null;
    const [whole,part='']=value.split('.');
    if (part.length>places) return null;
    return BigInt(whole+part.padEnd(places,'0'));
  }

  // Preview only. The service recalculates using the original USD / CKB grant on save.
  function previewGrant(fields, amount, action, decision, settled) {
    const ckb=value=>{
      const digits=String(value).padStart(9,'0');
      return digits.slice(0,-8)+('.'+digits.slice(-8)).replace(/0+$/,'').replace(/\.$/,'')+' CKB';
    };
    const [usd,total,paid,reserved]=grantKeys.slice(0,4).map(k=>units(fields[k].value.trim(),k==='grant_usd'?2:8));
    if (!usd || !total || paid==null || reserved==null) return {label:'请补全立项总额、实付与已批未付记录。'};
    const available=total-paid-reserved;
    if (available<0n) return {label:'已发放与已批准未付合计超过立项总量。'};
    const summary=(isCompletion(decision)?'结项前可用余额 ':'未批准余额 ')+ckb(available);
    let current=available;
    if(action==='approve') {
      if (!validFunding(amount)) return {label:summary};
      const numerator=units(amount.match(/[0-9.]+/)[0],2);
      current=total*numerator/(/[%％]$/.test(amount)?10000n:usd);
      if (current<=0n || current>available || (decision.includes('部分')&&current===available)) {
        return {label:summary+' · 请核对本次拨款额度'};
      }
    }
    const label=settled?'本次应核对尾款 ':'预计本次新增批准 ';
    return {label:summary+' · '+label+ckb(current), payout:current};
  }

  function checklistEditor(raw) {
    const details=el('details','execution-wide execution-check');
    const summary=el('summary','','逐项核验交付物');
    const fields=el('div','execution-check-fields');
    details.append(summary,fields);
    raw.parentElement.before(details);
    function field(name,label,tag='input') {
      const wrapper=el('label','execution-wide',label);
      const control=el(tag,'check-'+name);
      wrapper.append(control);
      fields.append(wrapper);
      return control;
    }
    const line=field('line','选择核验条目','select');
    const basis=field('basis','约定交付物及验收依据');
    const evidence=field('evidence','已提交材料或核验结果');
    basis.placeholder='例如 M2 要求在外部仓库运行 CI';
    evidence.placeholder='例如 #15 的 PR 与运行记录';
    const status=field('status','核验情况','select');
    for(const label of ['未核验','已核验','部分达标','未达标','待说明'])status.add(new Option(label,label));
    const message=el('div','wm-hint execution-wide');
    message.setAttribute('role','status');
    const add=button('check-add','加入核验记录',()=>write(true));
    const reset=button('check-reset','取消本条',()=>refresh());
    const actions=el('div','wm-line execution-wide');
    actions.append(add,reset);
    fields.append(actions,message);
    let previous='';
    function selection(){
      const existing=line.value!==''?raw.value.split('\n')[Number(line.value)]:'';
      const match=existing.match(/^【(未核验|已核验|部分达标|未达标|待说明)】(.*?)(?: ｜ (.*))?$/);
      basis.value=match?match[2]:existing;
      evidence.value=match?.[3]||'';
      status.value=match?.[1]||'未核验';
      add.textContent=line.value===''?'加入核验记录':'更新本条';
      previous=record();
      message.textContent='';
    }
    function record(){
      return '【'+status.value+'】'+basis.value.trim()+(evidence.value.trim()?' ｜ '+evidence.value.trim():'');
    }
    const pending=()=>previous!==record();
    function refresh(){
      line.replaceChildren(new Option('新增一项',''));
      raw.value.split('\n').forEach((value,i)=>{
        if(value.trim())line.add(new Option((i+1)+'. '+value.slice(0,60),String(i)));
      });
      line.parentElement.hidden=line.options.length===1;
      selection();
    }
    function write(explicit){
      if(!explicit&&!pending())return true;
      const fail=(control,text)=>{
        message.textContent=text;
        details.open=true;
        control.focus();
        return false;
      };
      if(!basis.value.trim())return fail(basis,'请填写本条交付物或验收依据。');
      if(status.value==='已核验'&&!evidence.value.trim())return fail(evidence,'请填写核验依据或结果。');
      const lines=raw.value.split('\n');
      if(line.value!=='')lines[Number(line.value)]=record();
      else if(lines.at(-1)==='')lines[lines.length-1]=record();
      else lines.push(record());
      const text=lines.join('\n');
      if(text.length>raw.maxLength)return fail(basis,'记录过长，请精简后再提交。');
      raw.value=text;
      refresh();
      message.textContent='已写入下方核验记录，保存决议后生效。';
      return true;
    }
    line.onchange=selection;
    raw.addEventListener('input',refresh);
    for(const input of [basis,evidence]){
      input.addEventListener('keydown',e=>{if(e.key==='Enter')e.preventDefault()});
    }
    refresh();
    return {details,write};
  }

  // One editor for the chair, the weekly confirmation and the manual override.
  // All three submit explicit evidence and the exact same funding terms.
  function executionFields({row,decision,budget,note,choices,initial,confirming=false,live=false,provisional=false,suggestedNote}) {
    const info = row.execution || {};
    const scenes = info.scenes || (typeof state !== 'undefined' && state?.ballot_rules?.execution) || {};
    const saved = row.review_scene ? row : {};
    const sameFloor=!saved.request_floor || String(saved.request_floor)===String(info.request_floor);
    const source = {...info, request_summary:sameFloor ? info.primary_summary || info.request_summary : '', ...saved};
    let scene = saved.review_scene || info.scene;
    const status = el('div','wm-reply-help');
    status.setAttribute('aria-live','polite');
    const options = el('div','wm-reply-options execution-options');
    const scope = el('label','execution-scene','本次评审事项');
    const select = el('select','wm-review-scene');
    select.name = 'review_scene';
    for (const [key,label] of Object.entries(sceneNames)) {
      if (key === scene || (!confirming && scenes[key]?.length)) select.add(new Option(label,key));
    }
    select.value = scene;
    select.disabled = confirming;
    scope.append(select);
    decision.parentElement.before(scope);
    budget.parentElement.after(options);
    options.append(status);
    const controls = {};
    function field(name,label,values,wide=false) {
      const wrapper = el('label',wide?'execution-wide':'',label);
      const control = el(values==='text'?'textarea':values?'select':'input', 'wm-' + name.replaceAll('_','-'));
      control.name = name;
      if (values === 'text') {
        control.rows=2;
        control.maxLength=name==='checklist'?12000:4000;
      } else if (values) {
        for (const [key,label] of Object.entries(values)) control.add(new Option(label,key));
      }
      if (source[name] || source[name]===0) control.value=source[name];
      wrapper.append(control);
      options.append(wrapper);
      controls[name]=control;
      return control;
    }
    const level = field('reminder_level','提醒类型',{first:'首次更新提醒',...reminderLabels});
    const milestone = field('milestone_id','里程碑期次');
    milestone.placeholder='例如 M2（选填）';
    const payment = field('funding_action','资金处理',{none:'本次不涉及拨款', approve:'批准本期拨款'});
    const format = field('notice_format','通知形式',noticeLabels);
    if (info.warning) options.append(withReferences(info.warning,row.topic_id,'wm-hint execution-wide'));
    for (const [key,label] of Object.entries({
      grant_usd:'立项总额（USD）', grant_ckb:'锁定总量（CKB）',
      paid_ckb:'已发放（CKB）', reserved_ckb:'已批准未付（CKB）', grant_source:'立项通知依据'
    })) {
      const control = field(key,label,null,key==='grant_source');
      if (key !== 'grant_source') control.inputMode='decimal';
      control.placeholder = key==='grant_source' ? '例如立项通知楼层或链接' : key==='paid_ckb'||key==='reserved_ckb' ? '无则填 0' : '按立项通知填写';
      if (['grant_usd','grant_ckb'].includes(key) && info[key] && !info.warning) control.readOnly=true;
    }
    const preview=el('output','execution-wide execution-preview');
    options.append(preview);
    const settlement=field('settlement_status','尾款状态',{'':'按纪要识别',approved:'仅批准，尚未发放',paid:'已发放'});
    const actual=field('settlement_ckb','本次实付（CKB）');
    actual.inputMode='decimal';
    actual.placeholder='按本次交易填写';
    const transaction=field('settlement_tx','本次付款凭证',null,true);
    transaction.placeholder='粘贴完整交易哈希或 Nervos Explorer 交易链接';
    transaction.spellcheck=false;
    for (const input of [actual,transaction]) {
      input.addEventListener('keydown',e=>{if(e.key==='Enter')e.preventDefault()});
    }
    const receiptHint=el('div','wm-reply-help');
    options.append(receiptHint);
    field('request_floor','申请楼层').inputMode='numeric';
    field('request_summary','申请人的诉求','text',true);
    const evidence=el('details','execution-wide');
    evidenceSections(evidence,source,row.topic_id);
    if (evidence.childElementCount) {
      evidence.dataset.section='evidence';
      evidence.prepend(el('summary','','查看依据与资金（编辑前记录）'));
      options.append(evidence);
    }
    const checklist=field('checklist','交付核验记录','text',true);
    checklist.placeholder='每项一行，注明验收依据、实际交付和核验结果';
    const checks=checklistEditor(checklist);
    field('follow_up','后续要求（可公开）','text',true);
    field('internal_note','内部备注（不用于起草）','text',true);
    let memo = provisional && !suggestedNote ? note.value : '';
    let publicText = memo ? '' : note.value;
    let lastWasMemo = !initial;
    budget.parentElement.firstChild.textContent='占立项总额比例或美元金额';
    budget.placeholder='例如 40% 或 400 USD';
    budget.addEventListener('keydown',e=>{if(e.key==='Enter')e.preventDefault()});
    const action = () => ({
      '通过评审':payment.value,'通过并结项':'all','部分通过并结项':'approve',
      '待补充说明':'defer','关停并部分拨款':'approve','关停且不再拨款':'stop','关停项目':'stop'
    })[decision.value] || 'none';
    const fundValues=()=>Object.fromEntries(grantKeys.map(k=>[k,controls[k].value.trim()]));
    const partial=globalThis.PartialSettlement?.editor(budget,fundValues,{correct:options,changed:refresh,
      paid:()=>settlement.value==='paid'||(!settlement.value&&decision.value===initial&&paymentReceipt(row))});
    const updates=el('div','execution-wide wm-reply-help');
    const last=(info.review_items||[]).filter(item=>item.status!=='handled'&&Number(item.floor)>Number(source.request_floor))
      .sort((a,b)=>Number(b.floor)-Number(a.floor))[0];
    if(last&&sameFloor){
      updates.append(withReferences('原申请 #'+source.request_floor+' · 后续回复 #'+last.floor+' '+
        (last.summary||'请核对新增内容'),row.topic_id,'wm-text'));
    }
    updates.hidden=true;
    options.prepend(updates);
    const proof=el('details','execution-wide partial-proof');
    const proofTitle=el('summary','','核对立项依据与历史款项');
    const originals=el('div','');
    proof.append(proofTitle,originals);
    preview.before(proof);
    proof.hidden=true;
    const locked=Object.fromEntries(grantKeys.map(k=>[k,controls[k].readOnly]));
    const edit=el('button','partial-edit','更正历史款项');
    edit.type='button';
    const enableEdit=()=>{
      for(const key of grantKeys) controls[key].readOnly=locked[key];
      edit.hidden=true;
    };
    edit.onclick=enableEdit;
    let partialVisible=false;
    function partialUI(value){
      const active=!!partial&&value==='部分通过并结项';
      if(active===partialVisible)return;
      partialVisible=active;
      updates.hidden=!active||!updates.childElementCount;
      if(active){
        const existing=value===initial&&budget.value;
        if(existing&&saved.settlement_input)budget.value=saved.settlement_input;
        partial.reset(true,existing?saved.settlement_basis||'add':'total');
        partial.showCondition(true,existing?saved.settlement_condition:'none');
        for(const key of grantKeys)originals.append(controls[key].parentElement);
        proof.hidden=false;
        proof.open=grantKeys.some(k=>!controls[k].value.trim());
        proof.append(edit);
        if(!proof.open){
          for(const key of grantKeys)controls[key].readOnly=true;
          edit.hidden=false;
        }else enableEdit();
        if(!existing&&!settlement.value)settlement.value='approved';
      }else{
        partial?.reset(false);partial?.showCondition(false);
        proof.hidden=true;
        enableEdit();
        for(const key of grantKeys)proof.before(controls[key].parentElement);
      }
    }
    function estimate(){
      preview.hidden=partialVisible||!['approve','all'].includes(action());
      if(partialVisible)return {payout:partial.refresh().grant};
      const settled=settlement.value==='paid' || (!settlement.value && decision.value===initial && paymentReceipt(row));
      const quote=preview.hidden?null:previewGrant(controls,budget.value.trim(),action(),decision.value,settled);
      preview.textContent=quote?.label || '';
      return quote;
    }
    budget.addEventListener('input',estimate);
    for (const key of grantKeys) controls[key].oninput=estimate;
    function refresh() {
      const value=decision.value, interim=value==='待定论', hidden=!value||value==='defer';
      const funding=action(), financial=['approve','all'].includes(funding);
      const completion=scene==='final' && isCompletion(value);
      partialUI(value);
      const paid=completion && settlement.value==='paid';
      controls.paid_ckb.parentElement.firstChild.textContent=completion?'尾款前已发放（CKB）':'已发放（CKB）';
      controls.reserved_ckb.parentElement.firstChild.textContent=completion?'尾款前已批未付（CKB）':'已批准未付（CKB）';
      settlement.parentElement.hidden=!completion;
      settlement.parentElement.classList.toggle('execution-wide',!paid);
      for (const input of [actual,transaction]) {
        input.parentElement.hidden=!paid;
        input.required=paid;
      }
      receiptHint.hidden=!completion;
      receiptHint.textContent=paid?'请核对实付金额和交易，本次尾款请勿重复计入上方的已发放金额。':
        settlement.value==='approved'?'回复中只写批准的尾款，不写已支付。':
        '决议说明中写明尾款已付、对应 CKB 数量和完整交易哈希或链接时，可自动识别。';
      if(lastWasMemo!==hidden && !confirming && provisional) {
        if (hidden) publicText=note.value;
        else if (!suggestedNote) memo=note.value;
        note.value=hidden?memo:publicText;
        lastWasMemo=hidden;
      }
      const tips = [];
      if (isCompletion(value)) tips.push('会议纪要只生成结项短回复。正式结项报告可稍后在「AI 起草」中单独生成。');
      if (value === '部分通过并结项') {
        tips.push('核定额包含此前已付与已批未付，本次仅批准差额。');
        if (partialVisible && partial.condition.value === 'after') {
          tips.push('请在后续要求中只填已确认的报告修改项。无需继续开发，报告补正不作为付款条件。');
        } else if (partialVisible && initial === value && !saved.settlement_condition && partial.condition.value === 'none') {
          tips.push('旧决议未单独记录补正时间。如有补正要求，请核对原决议并选择对应选项。');
        }
      }
      if (funding==='all') tips.push('全部尾款按立项锁定总量扣除此前已发放和已批准未付的 CKB 计算。');
      if (funding==='approve'&&!partialVisible) tips.push('比例只按立项总额计算。');
      if (financial) tips.push(completion?'保存纪要不会转账。':'此处只记录批准，不会执行付款。');
      estimate();
      if (value==='暂无沟通') tips.push('只保留纪要，无需起草。');
      if (interim) tips.push('仅确认收悉，不承诺验收结果或拨款。');
      if (value==='待补充说明') tips.push('请列出待核对的问题，保留原申请以便补件后复审。');
      if (value==='关停并部分拨款') tips.push('本次验收未通过，关停后酌付部分资金。');
      status.textContent=tips.join(' ');
      status.hidden=!tips.length;
      options.hidden=hidden || interim;
      checks.details.hidden=scene==='progress';
      level.parentElement.hidden=value!=='提醒更新';
      milestone.parentElement.hidden=scene!=='milestone';
      format.parentElement.hidden=!value.startsWith('关停');
      payment.parentElement.hidden=value!=='通过评审';
      budget.parentElement.hidden=funding!=='approve';
      budget.required=funding==='approve';
      for (const key of grantKeys) {
        controls[key].parentElement.hidden=!financial;
        controls[key].required=financial;
      }
      note.parentElement.hidden=interim || (confirming && hidden);
      note.parentElement.firstChild.textContent=hidden ? '内部备注' : '决议说明（可公开）';
      note.required=['关停项目','关停并部分拨款','关停且不再拨款','部分通过并结项','待补充说明','回应问题'].includes(value);
      controls.follow_up.required=partialVisible&&partial.condition.value==='after';
      controls.follow_up.placeholder=controls.follow_up.required?'填写结项后需补正的报告内容，如修正 H3 的验收结论并补充资金使用明细':'';
      note.placeholder=partialVisible?'填写部分验收及扣减依据（可公开，必填）':note.required?'填写可向申请人说明的理由或具体要求（必填）':'只填写已确认的公开意见';
    }
    function populate(values, selected) {
      decision.replaceChildren(new Option(confirming?'请选择本次决议':provisional?'仅记备注，保留原状态':'未决',''));
      for (const item of new Set([...values, selected].filter(Boolean))) {
        decision.add(new Option(item==='待定论'?'待定论 · 需回复':item,item));
      }
      if (live) decision.add(new Option('暂缓本项，不起草','defer'));
      decision.value=selected || '';
      if (selected !== '通过评审' || !payment.value) payment.value='none';
      refresh();
    }
    decision.addEventListener('change',()=>{
      payment.value='none';budget.value='';
      settlement.value=actual.value=transaction.value='';
      refresh();
    });
    settlement.onchange=()=>{
      actual.value=transaction.value='';
      refresh();
    };
    payment.onchange=()=>{budget.value='';refresh()};
    select.onchange=()=>{
      scene=select.value;
      populate(scenes[scene] || [],'');
      budget.value='';
      decision.dispatchEvent(new Event('change'));
    };
    populate(confirming?choices:scenes[scene]||info.choices||[],initial);
    return error=>{
      const value=decision.value;
      const fail=(field,msg)=>{error.textContent=msg;field.focus();};
      const base={decision:value,budget:'',note:note.parentElement.hidden?'':note.value.trim()};
      if (!value && confirming) return fail(decision,'请选择决议。');
      if (!value || value==='defer') return base;
      if (value==='待定论') return {...base,review_scene:scene};
      if (partialVisible&&partial.condition.value==='before')
        return fail(partial.condition,'请改选「待补充说明」或暂缓本项，不能直接批准尾款。');
      if (note.required && !base.note) return fail(note,note.placeholder);
      if (!checks.details.hidden&&!checks.write(false)) return;
      const output = {...base,review_scene:scene,funding_action:action()};
      if (partialVisible) {
        const terms=partial.read();
        if(terms.error)return fail(budget,terms.error);
        if(controls.follow_up.required&&!controls.follow_up.value.trim())return fail(controls.follow_up,controls.follow_up.placeholder);
        // An untouched legacy resolution already uses the incremental budget.
        // Keep its old snapshot stable when the operator is editing just the wording.
        if(!saved.settlement_basis&&saved.decision===value&&saved.budget===terms.budget&&
           terms.settlement_basis==='add'&&terms.settlement_condition==='none')output.budget=terms.budget;
        else Object.assign(output,terms);
      }else if (budget.required) {
        output.budget=budget.value.trim();
        if (!validFunding(output.budget)) return fail(budget,'请填写有效的美元金额或不超过 100% 的比例。');
      }
      if (actual.required) {
        const value=actual.value.trim();
        const amount=/^(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,8})?$/.test(value)
          ? units(value.replaceAll(',',''),8) : null;
        if (!amount) return fail(actual,'请填写本次实付的 CKB 数量，最多 8 位小数。');
        const payout=estimate()?.payout;
        if (payout!=null && amount!==payout) return fail(actual,'实付金额与本次尾款不一致，请核对本次交易和此前已发放金额。');
        if (!/^(?:https:\/\/explorer\.nervos\.org\/(?:(?:en|zh|zh-CN)\/)?transaction\/)?0x[a-f0-9]{64}\/?$/i.test(transaction.value.trim())) {
          return fail(transaction,'请粘贴完整交易哈希或 Nervos Explorer 交易链接。');
        }
      }
      // A saved payment must be cleared explicitly on edits. Otherwise an
      // omitted key would be restored from the previous version of the row.
      for (const key of settlementKeys) {
        if (saved[key] && controls[key].parentElement.hidden) output[key]='';
      }
      for (const [name,control] of Object.entries(controls)) {
        if (control.parentElement.hidden || name==='funding_action') continue;
        const text=control.value.trim();
        if (control.required && !text) return fail(control,'请核对立项通知、已发放数及已批未付数。');
        if (text || saved[name]) output[name]=text;
      }
      if (output.milestone_id) {
        const match=/^m?([1-9]\d{0,3})$/i.exec(output.milestone_id);
        if (!match) return fail(milestone,'请填写 M1 至 M9999 之间的里程碑期次。');
        output.milestone_id='M'+match[1];
      }
      if (isCompletion(value)) output.notice_format='short';
      return output;
    };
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
    const resubmission = field('重提许可', 'resubmission', resubmissionLabels);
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
      resubmission.value = source.resubmission || 'unspecified';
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
      const timeout = decision.value === '因超时关停';
      if (timeout) {
        tips.push(row.timeout_hint || '请刷新上会项目并核实公开补充要求及两个月内的申请人发言。');
        tips.push('仅关闭未立项申请，不涉及拒绝或终止资助。回复使用固定通知，发帖前请再核对有无新回复。');
      }
      resubmission.parentElement.hidden = decision.value !== '拒绝';
      if (!resubmission.parentElement.hidden && initial === '拒绝' && !row.resubmission) {
        tips.push('原记录未单列重提许可，请核对原说明。保存后以本次选择为准。');
      }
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
      budgetField.hidden = timeout || !paying() && (confirming ? !grant :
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
    const timeoutNote='委员会提出补充要求后超过两个月未收到申请人回复，决定关闭本次申请。';
    let previousNote = note.value;
    let previousChoice = decision.value;
    decision.addEventListener('change', () => {
      if (decision.value === '因超时关停') {
        previousNote = note.value;
        note.value = timeoutNote;
      } else if (previousChoice === '因超时关停' && note.value === timeoutNote) {
        note.value = previousNote === timeoutNote ? '' : previousNote;
      }
      previousChoice = decision.value;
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
      if (fields.decision === '因超时关停' && !row.pending_timeout)
        return fail(decision, '未核实超时依据，请刷新上会项目再检查申请人的最新回复。');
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
      for (const control of [resubmission, matter, milestone, funding, reminder, scope, format]) {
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
    const args={row,phase,decision,choices,initial,budget,note,provisional,suggestedNote:options.suggestedNote};
    const info=row.execution;
    const current=choices.length && (row.review_scene || (info?.scene && !info.legacy &&
      (info.has_evidence!==false || info.manual)));
    let readFields=current?executionFields(args):decisionFields(args);
    if (!current && choices.length && phase==='in_progress' && info?.scenes) {
      // Never reinterpret an earlier vote or amount. Require a new decision on conversion.
      const upgrade=button('execution-upgrade','按本次评审事项重新记录',()=>{
        const fresh=decision.cloneNode(false);
        decision.replaceWith(fresh);
        fields.querySelector('.wm-reply-options').remove();
        budget.value='';
        readFields=executionFields({...args,decision:fresh,initial:'',row:{...row,execution:{...info,scene:info.scene||'progress'}}});
        fresh.onchange=explain;
        upgrade.remove();
        explain();
      });
      decision.parentElement.before(upgrade);
    }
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
      const selected=fields.querySelector('.wm-decision').value;
      save.textContent = options.saveText || (memoOnly ? '保存备注' : !automatic ? '保存修改' :
        selected ? '保存手动决议' : '保存备注');
      if (!weekly) return;
      if (row.reopen_required) {
        hint.textContent = row.terminal_stage ? row.reason :
          '此前已发布，本周仅可保存内部备注。如需重新决议，请先在上会项目开启新一轮评审。';
        return;
      }
      if (isPrior(row)) {
        hint.textContent = '仅更新这条纪要或备注。已发布的回复不变，本周不会重复起草。';
        return;
      }
      hint.textContent = (!automatic && !options.memoOnly ? '只修改这条原始决议。' : selected ?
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
    const proposals=new Set(context.items.filter(i=>i.budget&&i.decision===row.majority).map(i=>(i.budget_basis||'')+'|'+i.budget));
    const warning = [context.split ? '委员表态有分歧，请核对原话。' : '',
      proposals.size>1?'委员建议的拨款金额不一致，请核对后填写。':'',row.reason].filter(Boolean).join(' ');
    if (warning) dialog.append(el('div', 'wm-hint', warning));
    dialog.append(originals(context.items));

    const phase = phaseOf(row);
    const active = phase === 'in_progress';
    const review=active && row.execution?.scene && !row.execution.legacy && !approvals.includes(row.majority) &&
      (row.execution.has_evidence!==false || row.execution.manual) ? row.execution : null;
    const choices = confirmOptions(phase, row.majority, review, row.can_close_timeout);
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
    const readFields = (review?executionFields:decisionFields)({row, phase, decision, choices, initial, budget, note, confirming:true});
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
      const controls = dialog.querySelectorAll(':is(input, textarea, select, button):enabled');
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
        const original = note.value;
        suggest.disabled = save.disabled = true;
        suggest.textContent = '整理中…';
        try {
          const text = await options.onSuggest(row);
          if (!dialog.open) return;
          if (!text?.trim()) throw new Error('未生成建议，请手动填写。');
          const adopt = button('wm-adopt', '采用建议', () => {
            if (note.value !== original && !confirm('手填说明已有变化，确认替换为建议文字？')) return;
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
          suggest.textContent = error.textContent ? '重试 AI 整理' : 'AI 整理建议';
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
    const open = new Map([...container.querySelectorAll('.wm-row.is-open')].map(node => [node.dataset.key,openSections(node)]));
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
      const eligible = !prior && options.canDraft && row.selectable && !['success','unknown'].includes(result?.status);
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
      const meta = [sceneNames[row.review_scene || row.execution?.scene] || phases[phaseOf(row)], round,
        row.past_round ? '历史轮次' : sourceLabel(row), context.items.length + ' 条意见'];
      project.append(title, el('div', 'wm-meta', meta.filter(Boolean).join(' · ')));
      for (const notice of row.first_notices || []) project.append(firstNoticeLine(row.topic_id, notice));
      const decision = el('div', 'wm-choice');
      decision.append(el('strong', '', decisionLabel(row)));
      const reply = replyLabel(row);
      if (reply) decision.append(el('span', 'wm-meta', reply));
      const tx=paymentReceipt(row)?.tx_hash;
      if (tx) {
        const receipt=el('a','wm-link','查看尾款交易 ↗');
        receipt.href='https://explorer.nervos.org/transaction/'+tx;
        receipt.target='_blank';
        receipt.rel='noopener noreferrer';
        decision.append(receipt);
      }
      if (row.budget) decision.append(el('span', 'wm-money', (row.decision==='部分通过并结项'?'本次补发 ':'')+amountLabel(row.budget)));
      else if (row.confirmable && row.phase !== 'in_progress' && row.majority === '通过') {
        decision.append(el('span', 'wm-hint', '待核金额'));
      }
      if (context.split) decision.append(el('span', 'wm-hint', '表态有分歧'));
      const summary = [row.note, row.memo && '备注 · ' + row.memo].filter(Boolean).join(' / ') || row.reason;
      const note = el('div', 'wm-summary', summary || '—');
      note.title = summary || '';
      const status = el('div', 'wm-state');
      const progress = {working:'起草中', success:'已起草', error:'起草失败', unknown:'结果待核对'}[result?.status];
      const color = result?.status === 'error' || row.publication_warning ? 'wm-hint' : row.selectable ? 'wm-ready' :
        row.confirmable || row.needs_reply ? 'wm-hint' : '';
      status.append(el('strong', color, progress || row.status));
      if (row.publication_warning) {
        status.append(withReferences(row.publication_warning, row.topic_id, 'wm-hint'));
      } else if (row.followup_reason) {
        const floor = row.followup_floor;
        status.append(floor ? link(row.topic_id, row.followup_reason + ' #' + floor, floor) :
          el('span', 'wm-hint', row.followup_reason));
      }
      if (prior && /^\d+$/.test(row.topic_id) && /^\d+$/.test(prior.floor)) {
        const reply = link(row.topic_id, '第 ' + prior.floor + ' 楼', prior.floor);
        reply.title = '查看 ' + prior.reply_week + ' 当周的公开回复';
        status.append(reply);
      }
      if (row.reason) status.title = row.reason;
      if (result?.message) status.append(el('div', result.status === 'success' ? 'wm-ready' : 'wm-hint', result.message));
      const action = el('div', 'wm-action');
      const oldMaterial=row.reconcile_mode==='late_round' && row.past_round;
      if (row.reconcile_required)status.append(el('span','wm-hint','请打开「跨周评审归并」复核'));
      if (!oldMaterial && !row.reconcile_required && !row.continuation_week && options.canEdit) {
        const edit = button('wm-edit', '编辑', () => editResolution(row, {
          context, onDirty:options.onDirty, onSave:fields => options.onEdit(row, fields)
        }));
        edit.setAttribute('aria-haspopup', 'dialog');
        edit.title = '编辑纪要 · ' + row.project;
        action.append(edit);
      }
      if (!oldMaterial && !row.reconcile_required && !row.continuation_week && options.canEdit && row.meeting_id && 'memo' in row && !row.reopen_required) {
        action.append(button('wm-edit-memo', '备注', () => editResolution(row, {
          context, title:'编辑内部备注', memoOnly:true, saveText:'保存备注', onDirty:options.onDirty,
          onSave:fields => options.onEdit(row, {...fields, memo_only:true})
        })));
      }
      if (!prior && options.canEdit && row.confirmable && !row.reopen_required) {
        action.append(button('wm-confirm', '核对', () => confirmDialog(row, context, options)));
      }
      const target = row.past_round ? rows.find(other => other.topic_id === row.topic_id && !other.past_round) : row;
      if (options.canEdit && options.canDraft && options.onHistory && target?.history_available &&
          (!row.past_round || context.items.some(item => item.note))) {
        const use = button('wm-use-history',row.past_round ? '选用意见' : '历史意见起草',
          () => options.onHistory(target, row.past_round ? row.round : ''));
        use.title = '选择同一项目的历史意见拟补件稿，原票和计票不变';
        use.setAttribute('aria-haspopup','dialog');
        action.append(use);
      }
      for (const control of action.children) control.disabled = busy;
      grid.append(select, project, decision, note, status, action);
      article.append(grid);
      function expand(show, previous) {
        title.setAttribute('aria-expanded', String(show));
        article.classList.toggle('is-open', show);
        if (show) {
          article.append(details(row, context));
          restoreSections(previous,article);
        }
        else article.querySelector('.wm-detail')?.remove();
      }
      expand(open.has(row.key), open.get(row.key));
      list.append(article);
    }
  }

  window.MinutesTable = {render, editResolution, isPrior, groups, decisionOptions, confirmOptions, validFunding,
    decisionLabel, replyLabel, recordedReply, replyKeys, resubmissionLabels, sceneNames, reviewCard, agreementCard, executionFields,
    refreshAgreement, isFinalCompletion, completionLabels};
})();
