// Project tracking and payment reminders are independent of the optional offline ledger.
(() => {
  'use strict';
  const root=document.getElementById('view-funds');
  const validTopic=/^[1-9]\d{0,17}$/;
  const states={not_imported:'未导入',needs_review:'待核对',matched_offline:'已离线匹配'};
  const directions={funding:'主钱包 → 项目多签',payout:'项目多签 → 申请人',refund:'项目多签 → 主钱包'};
  const issues={
    recipient_changed:'收款依据有变化',source_changed:'原决议或凭证依据有变化',approval_pending:'批准记录待复核',
    changed_evidence:'历史凭证有变化',recipient_unknown:'收款人待核',notice_pending:'公告待核',wallet_conflict:'钱包记录有冲突',
    invalid_settlement:'结算交易号待核',multiple_pages:'同轮有多个项目页',shared_wallet:'多个项目共用钱包',
    status_mismatch:'项目状态不一致',wallet_invalid:'钱包地址待核',amount_unresolved:'金额待核',
    missing_or_ambiguous_hash:'无法确定交易号',blank:'来源记录为空',grant_conflict:'同轮立项金额不一致',
    allocation_mapping:'资金分配归属待核',unlinked_parent:'上级项目页待核',topic_conflict:'项目编号不一致',
    missing_topic:'缺少项目编号',unknown_topic:'项目编号待核'
  };
  const sources={project:'项目跟踪',decision:'纪要决议',async:'异步纪要',published:'已发布回复',report:'历史报告',archive_output:'历史输出',
    notice_output:'公告输出',notice:'公告',wallet:'钱包映射',project_page:'项目页',fund_usage:'资金使用',adjustments:'调整记录',
    transactions:'交易记录',fund_allocations:'资金分配',review_issue:'待核事项',review_project:'项目钱包快照',
    review_projects:'项目归属登记',review_recipients:'收款地址登记',review_advances:'垫付登记',
    review_disposition:'历史依据说明'};

  function available(){
    const s=state?.session;
    if(!s || s.auth_method==='demo')return false;
    if(state.config?.team_mode===false)return s.username==='local-admin' && s.role==='administrator';
    return state.config?.team_mode===true && s.committee_member===true &&
      ['operator','approver','administrator'].includes(s.role);
  }
  function add(parent,tag,text,cls){
    const el=document.createElement(tag);
    if(text!=null)el.textContent=text;
    if(cls)el.className=cls;
    parent.append(el);
    return el;
  }
  const topicId=id=>validTopic.test(id)&&(typeof id==='string'||Number.isSafeInteger(id))?String(id):'';
  function projects(payments){
    const names=new Map();
    function include(id,title){
      if(topicId(id)&&title)names.set(String(id),String(title));
    }
    for(const key of ['pre_review','submitted','pending','in_progress','completion','closure','rejection']){
      const rows=key==='pre_review'?preReview():boardClassified()[key];
      for(const row of rows||[])include(row.id,row.title);
    }
    // Keep every active reminder, including topics absent from project tracking.
    const rows=new Map();
    for(const record of payments){
      const id=topicId(record.topic_id);
      if(!id)continue;
      if(!names.has(id))include(id,record.title);
      if(!rows.has(id))rows.set(id,{weeks:[]});
      rows.get(id).weeks.push(record.week);
    }
    for(const p of state.project_tracking?.projects||[]){
      const id=topicId(p.topic_id);
      if(!id)continue;
      include(id,p.name);
      const status=trackingCategory(p);
      if(!hasTrackingFunding(p,status))continue;
      const row=rows.get(id)||{weeks:[]};
      // Match the tracking page's own projection, including closed rounds and manual values.
      row.amounts=fundingDisplay(p);
      row.project=p;
      row.closed=paidOnly(status);
      row.stage={'In-Progress':'在研',Completion:'已结项',Closure:'已关停'}[status];
      rows.set(id,row);
    }
    return {names,rows};
  }

  const value=x=>x==null||x===''?'待核':String(x);
  // Preserve decimal text, including amounts too precise for a JS Number.
  const money=(x,unit='CKB')=>x==null||x===''?'待核':
    String(x).replace(/^-?\d+/,n=>n.replace(/\B(?=(\d{3})+$)/g,','))+' '+value(unit);
  function amountCell(tr,label,item){
    const cell=add(tr,'td',null,'fv-amount');
    add(cell,'span',label,'fv-mobile-label');
    if(!item){add(cell,'span','—');return}
    add(cell,'span',item.display==='不适用'?'未见立项 · 不适用':item.display||'待核',item.display?'':'fv-alert');
    if(item.extra)add(cell,'small',item.extra);
    if(item.manual)add(cell,'small','手填','fv-manual');
    if(item.conflict&&item.display)add(cell,'small','待核','fv-alert');
  }
  function projectTable(panel,rows,names,lookup,track,showSource){
    if(!rows.size){
      return new Map();
    }
    const table=add(panel,'table',null,'fv-projects');
    table.setAttribute('aria-label','项目资金和付款提醒');
    const head=table.createTHead().insertRow();
    for(const label of ['项目','批准','已发放','付款提醒','核对'])add(head,'th',label).scope='col';
    const body=table.createTBody(), buttons=new Map();
    for(const [id,{weeks,amounts,stage,project}] of rows){
      const tr=body.insertRow(), title=add(tr,'th');
      title.scope='row';
      const name=names.get(id)||'未命名项目';
      if(amounts){
        const link=add(title,'button',name+' ›','fv-topic');
        link.setAttribute('aria-label','查看项目跟踪 '+name+' #'+id);
        link.onclick=()=>track(id);
      }else add(title,'strong',name);
      add(title,'small',['#'+id,stage].filter(Boolean).join(' · '));
      if(amounts?.round_id&&amounts.round_id!==id)add(title,'small','与 #'+amounts.round_id+' 同轮，共用发放记录');
      amountCell(tr,'批准',amounts?amounts.approved:{});
      amountCell(tr,'已发放',amounts?.paid||{});
      const reminders=add(tr,'td');
      if(weeks.length){
        add(reminders,'span','付款待跟进','fv-alert');
        for(const week of weeks)if(week)add(reminders,'small',week+' 周');
      }else add(reminders,'span','—','fv-no-reminder');
      const cell=add(tr,'td');
      if(project){
        const source=add(cell,'button','看来源');
        source.setAttribute('aria-label','看来源 '+name+' #'+id);
        source.setAttribute('aria-haspopup','dialog');
        source.onclick=()=>showSource(project);
      }
      const button=add(cell,'button','查台账');
      button.setAttribute('aria-label','查台账 '+name+' #'+id);
      button.setAttribute('aria-expanded','false');
      button.onclick=()=>lookup(id,button);
      buttons.set(id,button);
    }
    return buttons;
  }
  function render(out,data,title){
    const heading=add(out,'div',null,'fv-heading');
    add(heading,'h2',title);
    add(heading,'span',states[data.state],data.state==='matched_offline'?'fv-status':'fv-alert');
    if(data.group!==data.topic_id)add(out,'p','本主题与 #'+data.group+' 属于同一资助轮，共用以下核对结果。');
    if(data.state==='not_imported'){
      add(out,'p','尚未导入离线台账。此处暂时无法核对凭证，列表金额仍以项目跟踪为准。');
      return;
    }
    if(data.review.length)add(out,'p',data.review.map(k=>Object.hasOwn(issues,k)?issues[k]:'其他依据待核').join('、'),'fv-alert');
    const amounts=add(out,'dl',null,'fv-totals');
    for(const [kind,label] of Object.entries(directions)){
      const pair=add(amounts,'div');
      add(pair,'dt',label);
      add(pair,'dd',money(data['matched_'+kind]));
    }
    add(out,'p','以上金额仅统计本轮已匹配的有效凭证。未匹配表示凭证有缺口，不能据此判断是否付清。');

    function records(label,rows,describe,expanded=false){
      if(!rows.length)return;
      const section=add(out,'details');
      section.open=expanded;
      add(section,'summary',label+' · '+rows.length);
      for(const row of rows){
        const [lead,...lines]=describe(row);
        const item=add(section,'div',null,'fv-entry');
        add(item,'strong',lead);
        for(const line of lines)add(item,'p',line);
      }
    }
    const basis=ref=>{
      const a=ref&&data.approvals.find(a=>a.ref===ref);
      return a?a.week+' 周第 '+a.round+' 轮决议':'批准记录待核';
    };
    records('批准依据',data.approvals,a=>[
      a.week+' 周 · 第 '+a.round+' 轮 · '+(a.current?'本次批准 ':'原依据已失效 · 原批准 ')+money(a.amount),
      '引用立项额 '+money(a.grant)+'　未匹配 '+money(a.unmatched_ckb)+
        (a.paid_ckb!=null?'　实付 '+money(a.paid_ckb):'')+
        (a.rounding_delta_ckb!=null?'　取整差额 '+money(a.rounding_delta_ckb):'')
    ],true);
    records('付款及收款凭证',data.proofs,p=>[
      (p.stale?'已失效 · ':'')+directions[p.kind]+'　'+money(p.amount,p.asset),
      p.network+' · 区块 '+value(p.block_number)+' · 输出 #'+p.output_index+' · 依据 '+basis(p.decision_ref),p.tx_hash
    ],true);
    records('交易明细',data.transactions,t=>[
      t.network+' · '+t.tx_hash,
      '整笔手续费 '+money(t.fee_ckb)+'　找零 '+money(t.change_ckb),
      '共 '+t.output_count+' 个输出　匹配序号 '+t.matched_indices.join('、')
    ]);
    records('历史引用（不重复计入）',data.historical_references,h=>[
      (h.matched?'历史已匹配':'历史待核')+' · '+money(h.amount,h.asset),
      '主题 #'+value(h.talk_topic)+' · 楼层 '+value(h.floor)+' · '+value(h.network)+' · 输出序号 '+value(h.index),value(h.tx)
    ]);
    const counts=Object.entries(data.sources).map(([k,n])=>(Object.hasOwn(sources,k)?sources[k]:'其他来源')+' '+n);
    if(counts.length)add(out,'p','同轮来源　'+counts.join(' · '));
    else add(out,'p','该主题尚无可核对的同轮记录，请确认主题号。');
  }

  // Keep navigation state only for the identity that opened the page.
  let kept={};
  function leave(){
    window.SparkFunds.updateReminders=null;
    root.replaceChildren();
    if(!available()||!kept.session?.())kept={};
  }
  function refresh(){
    const returning=!root.childElementCount;
    leave();
    if(!root.classList.contains('active')||!available())return;
    if(!kept.session)kept={session:captureReadSession(),text:'',payments:[]};
    const session=kept.session;
    const panel=add(root,'section',null,'panel');
    const heading=add(panel,'div',null,'fv-heading');
    add(heading,'h2','项目资金');
    const actions=add(heading,'div',null,'fv-links');
    const tracking=add(actions,'button','项目跟踪 →');
    if(state.config.notion_enabled!==false){
      const chain=add(actions,'button','链上交易检索 →');
      chain.onclick=()=>{
        if(!current()||state.config.notion_enabled===false||!switchView('notion'))return;
        const anchor=document.getElementById('scanChainMain');
        anchor.focus({preventScroll:true});
        anchor.closest('section').scrollIntoView({block:'center'});
      };
    }
    add(panel,'p','金额来自项目跟踪，可查看来源。「待核」表示依据不足或有差异。付款提醒仅供核对，不代表欠款。');
    const failed=!!state.project_tracking?.import_errors?.length;
    if(failed)add(panel,'p',state.project_tracking.projects?.length?
      '部分项目跟踪记录未能导入，金额可能不完整。':'项目跟踪记录读取失败，请核对数据文件。','fv-alert');
    const form=add(panel,'form');
    const input=add(form,'input');
    input.type='search';
    input.autocomplete='off';
    input.placeholder='按项目名称或 Talk 主题号筛选';
    input.value=kept.text;
    input.setAttribute('aria-label','项目名称或 Talk 主题号');
    add(form,'button','查询台账').type='submit';
    const tools=add(panel,'div',null,'fv-tools');
    const toggle=add(tools,'button',null,'fv-past');
    const counter=add(tools,'span');
    counter.setAttribute('role','status');
    const updates=add(tools,'div',null,'fv-updates');
    const note=add(updates,'span');
    note.setAttribute('role','status');
    window.SparkFunds.updateReminders=readReminders;
    add(updates,'button','更新提醒').onclick=readReminders;
    const out=add(panel,'div',null,'fv-result');
    out.setAttribute('role','status');
    const list=add(panel,'div');
    let names,rows,buttons,expanded,ledgerRequest=0,reminderRequest=0;
    const label=id=>'#'+id+(names.has(id)?' · '+names.get(id):'');
    const past=row=>!row.weeks.length&&row.closed;
    function current(){
      if(!panel.isConnected||!root.classList.contains('active'))return false;
      if(session()&&available())return true;
      leave();
      add(root,'p','登录状态已变化，请刷新工作台后再查询。');
      return false;
    }
    function collapse(){
      ledgerRequest++;
      kept.ledger='';
      out.replaceChildren();
      if(!expanded)return;
      expanded.button.setAttribute('aria-expanded','false');
      expanded.button.textContent='查台账';
      expanded.button.setAttribute('aria-label',expanded.label);
      tools.after(out);
      expanded.detail.remove();
      expanded=null;
    }
    // Search the displayed projects first. Allow exact Talk IDs outside tracking.
    function matches(){
      const text=input.value.trim().toLowerCase();
      if(!text)return {ids:[],topic:''};
      const id=text.replace(/^#/,'');
      if(/^\d+$/.test(id))return {ids:rows.has(id)?[id]:[],topic:validTopic.test(id)?id:''};
      const match=k=>label(k).toLowerCase().includes(text);
      const ids=[...rows.keys()].filter(match);
      const candidates=ids.length?ids:[...names.keys()].filter(match);
      return {ids,topic:candidates.length===1?candidates[0]:''};
    }
    function filter(){
      const searching=!!input.value.trim();
      const found=new Set(matches().ids);
      let total=0;
      for(const [id,button] of buttons){
        const closed=past(rows.get(id));
        if(closed)total++;
        const hide=searching?!found.has(id):closed&&!kept.past;
        button.closest('tr').hidden=hide;
        if(hide&&expanded?.button===button)collapse();
      }
      const table=list.querySelector('table');
      if(table)table.hidden=searching?!found.size:!kept.past&&total===rows.size;
      toggle.hidden=searching||!total;
      toggle.textContent=(kept.past?'收起':'显示')+'已结项和已关停 · '+total;
      toggle.setAttribute('aria-expanded',String(!!kept.past));
      counter.textContent=searching?(found.size?'找到 '+found.size+' 个项目':'列表中无匹配项目，可按主题号查台账。'):'';
    }
    input.oninput=()=>{
      if(!current())return;
      kept.text=input.value;
      kept.row='';
      collapse();
      filter();
    };
    toggle.onclick=()=>{if(current()){kept.past=!kept.past;filter()}};
    form.onsubmit=e=>{
      e.preventDefault();
      if(!current())return;
      const {topic}=matches();
      if(expanded&&topic===expanded.id){
        if(!expanded.failed)return;
        collapse();
      }
      lookup(topic,buttons.get(topic));
    };
    tracking.onclick=()=>{
      if(!current())return;
      const id=matches().topic;
      if(id)track(id);
      else if(switchView('timeline'))switchTimelineTab('tracking');
    };
    function track(id){
      if(!current())return;
      kept.row=id;
      if(kept.ledger!==id)kept.ledger='';
      jumpToTracking(id);
    }
    function draw(){
      // Keep the input and any pending ledger response while only the rows change.
      const open=expanded?.id, retry=expanded?.failed;
      if(open)tools.after(out);
      list.replaceChildren();
      ({names,rows}=projects(kept.payments));
      buttons=projectTable(list,rows,names,lookup,track,project=>{
        if(current())openFunding(project,{readOnly:true});
      });
      filter();
      if(open){
        const button=buttons.get(open);
        if(button&&!button.closest('tr').hidden){
          attach(open,button);
          expanded.failed=retry;
        }else collapse();
      }
    }
    // A reminder read must not mutate the meeting agenda or overwrite newer reads.
    async function readReminders(){
      if(!current())return;
      const ticket=++reminderRequest;
      if(!rows.size)list.replaceChildren();
      note.textContent='正在更新付款提醒…';
      note.className='';
      try{
        const {records}=await api('/api/business-records');
        if(!current()||ticket!==reminderRequest)return;
        if(!Array.isArray(records)||records.some(r=>!Array.isArray(r?.tasks)||r.tasks.some(t=>typeof t!=='string'||!t)))throw Error();
        const payments=records.filter(r=>r.tasks.some(CommitteeTasks.isPaymentTask))
          .map(({topic_id,title,week})=>({topic_id,title,week}));
        if(payments.some(r=>!topicId(r.topic_id)))throw Error();
        if(JSON.stringify(payments)!==JSON.stringify(kept.payments)){
          kept.payments=payments;
          draw();
        }
        kept.read=fmtDate(new Date().toISOString());
        note.textContent='付款提醒读取于 '+kept.read;
        if(!failed&&!rows.size)list.textContent='暂无项目资金记录或付款提醒。可输入主题号单独查询台账。';
      }catch{
        if(!current()||ticket!==reminderRequest)return;
        note.className='fv-alert';
        note.textContent='付款提醒未能更新，'+(kept.read?'仍显示 '+kept.read+' 的记录。':'请稍后重试。');
      }
    }
    function attach(id,button){
      const detail=document.createElement('tr');
      detail.className='fv-detail';
      button.closest('tr').after(detail);
      const cell=detail.insertCell();
      cell.colSpan=5;
      cell.append(out);
      expanded={id,button,detail,label:button.getAttribute('aria-label')};
      button.setAttribute('aria-expanded','true');
      button.textContent='收起';
      button.setAttribute('aria-label','收起台账 '+label(id));
    }
    async function lookup(id,button){
      if(!current())return;
      const close=button&&expanded?.button===button;
      collapse();
      if(close)return;
      if(!id){out.textContent='请选择列表中的具体项目，或输入 1 至 18 位的正整数主题号。';return}
      if(button){
        kept.row=id;
        kept.ledger=id;
        attach(id,button);
      }
      const ticket=ledgerRequest;
      out.textContent='正在读取 #'+id+' 的台账…';
      try{
        const data=await api('/api/funds/ledger?topic_id='+id);
        if(!current()||ticket!==ledgerRequest)return;
        if(data.topic_id!==id||!Object.hasOwn(states,data.state)||data.currency!=='CKB')throw Error();
        out.replaceChildren();
        render(out,data,label(id));
      }catch(err){
        if(!current()||ticket!==ledgerRequest)return;
        if(expanded)expanded.failed=true;
        out.textContent=err.status===401||err.status===403?'无法查阅，请核对登录身份和权限。':
          err.recoveryRequired?'台账校验失败，请联系管理员核对备份。':'未能读取该项目台账，请核对主题号后重试。';
      }
    }
    draw();
    const last=buttons.get(kept.row);
    if(last&&!last.closest('tr').hidden){
      if(kept.ledger===kept.row)lookup(kept.row,last);
      if(returning)last.closest('tr').scrollIntoView({block:'center'});
    }
    readReminders();
  }
  window.SparkFunds={available,refresh,leave};
})();
