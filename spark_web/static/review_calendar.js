/* Shared schedule. Only the server selects the owner of a ballot. */
(() => {
  'use strict';
  const bar=document.getElementById('cycleBar'), settings=document.getElementById('cycleSettings');
  if(!bar || !settings)return;
  const minutesButton=document.getElementById('weeklyReconcile');
  const names=['','一','二','三','四','五','六','日'];
  const states={live:'会议中',finished:'本期评审已结束',cancelled:'会议临时取消 · 异步评审继续',
    scheduled:'计划会议',overdue:'已过计划时间 · 异步评审继续',soon:'会议即将开始'};
  const url='/api/meeting-calendar';
  let model, week='', pending=false, dialog, request=0;
  function node(parent,tag,value,cls=''){
    const e=document.createElement(tag);e.className=cls;e.textContent=value;parent.append(e);return e;
  }
  function button(parent,label,fn,cls=''){
    const b=node(parent,'button',label,cls);b.type='button';b.onclick=fn;return b;
  }
  const range=e=>e.week.slice(5).replace('-','/')+' – '+e.end.slice(5).replace('-','/');
  function form(title){
    if(dialog?.open)dialog.close();
    dialog=node(document.body,'dialog','','comment-dialog cycle-dialog');
    dialog.setAttribute('aria-label',title);
    dialog.onclose=event=>event.currentTarget.remove();
    const f=node(dialog,'form','');
    node(f,'h3',title);
    return f;
  }
  function buttons(f,send,label='保存'){
    const error=node(f,'div','','cycle-error');error.setAttribute('role','alert');
    const line=node(f,'div','','actions');
    button(line,'返回',()=>dialog.close());
    const b=node(line,'button',label,'primary');b.type='submit';
    const owner=dialog;
    f.onsubmit=async e=>{
      e.preventDefault();if(pending)return;
      pending=true;b.disabled=true;error.textContent='';
      try{
        const result=await api(url,{method:'POST',body:JSON.stringify(send())});
        request++;model=result;owner.close();draw();
        await refreshRecords('meeting-items');
        toast('已更新委员会日程。');
      }catch(err){error.textContent=err.message; if(!owner.open)toast(err.message,true)}
      finally{pending=false;b.disabled=false}
    };
    owner.showModal();
  }
  function defaults(){
    const e=model.periods[0], r=model.rule;
    const f=form('委员会例会设置');
    node(f,'p','全体委员共享 · 北京时间（UTC+8）。已单独调整的会议不受影响。','muted');
    const day=node(node(f,'label','每周'),'select','');day.name='weekday';
    for(let i=1;i<=7;i++)day.add(new Option('星期'+names[i],i,false,r.weekday===i));
    const clock=node(node(f,'label','例会时间'),'input','');clock.type='time';clock.required=true;clock.value=r.clock;
    const lead=node(node(f,'label','会前提醒（分钟，0 关闭）'),'input','');
    Object.assign(lead,{type:'number',min:0,max:1440,value:r.lead,required:true});
    buttons(f,()=>({action:'settings',week:e.week,revision:e.revision,weekday:Number(day.value),clock:clock.value,lead:Number(lead.value)}));
  }
  function edit(e,action){
    const title={reschedule:'调整本次会议',restore:'恢复例会时间',cancel:'临时取消会议',finish:'结束本期评审'}[action];
    const f=form(title);
    node(f,'p',e.week+' 至 '+e.end+' 期 · 北京时间','muted');
    const body={action,week:e.week,revision:e.revision};
    if(action==='reschedule'){
      const when=node(node(f,'label','本次会议时间'),'input','');
      Object.assign(when,{type:'datetime-local',required:true,min:e.week+'T00:00',value:e.planned});
      node(f,'p','可以跨周。原期议题继续评审，新一期照常收集材料。','muted');
      buttons(f,()=>({...body,planned:when.value}),'确认调整');return;
    }
    if(action==='finish'){
      node(f,'p','共 '+e.total+' 项，已处理 '+e.settled+' 项，等待或无需回复 '+e.waiting+' 项。');
      node(f,'p','保留 '+e.keep.length+' 项未决事项。已确认的决议和未发布的草稿继续留在原期，不会自动发帖。');
      body.work_version=e.work_version;
    }else node(f,'p',action==='cancel'?'只取消这次会议，委员仍可继续提交本期意见。后续例会照常。':'本次会议将改回统一设置的星期和时间。');
    buttons(f,()=>body,'确认'+(action==='cancel'?'取消会议':action==='restore'?'恢复':'结束本期'));
  }
  // Only display the server's original submissions. Never combine or total votes in the browser.
  const reconcileURL='/api/review-reconcile';
  const day=(w,offset)=>{
    const d=new Date(w+'T00:00:00Z');
    d.setUTCDate(d.getUTCDate()+offset);
    return d.toISOString().slice(0,10);
  };
  function dates(w){
    const end=day(w,6);
    return w+' 至 '+(w.slice(0,4)===end.slice(0,4)?end.slice(5):end);
  }
  const pairLabel=w=>dates(day(w,-7))+'　与　'+dates(w);
  function localStamp(value){
    if(/^\d{4}-\d{2}-\d{2}$/.test(value))return value+' 北京时间 · 具体时刻待核';
    const date=new Date(value);
    return !value||Number.isNaN(date.valueOf())?'提交时间待核':
      date.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})+' 北京时间';
  }
  function amountLabel(value,opinion=false){
    const partial=value.decision==='部分通过并结项';
    if(!value.budget)return partial?'金额未填':'';
    const basis=({total:'累计核定',add:'本次补发',cut:'不再发放'})[value.budget_basis];
    const label=partial?(opinion?basis||'旧建议 · 口径待核':'本次补发'):(opinion?'建议':'金额');
    const unit=/^\d+(\.\d+)?$/.test(value.budget)?' USD':'';
    return label+' '+value.budget+unit;
  }
  function showPeriod(parent,period,w,side,topic){
    const section=node(parent,'section','','cr-period');
    const head=node(section,'div','');
    node(head,'strong',side+' · '+dates(w));
    if(!period){
      node(section,'p','本期没有该项目记录。','muted');
      return;
    }
    const phase=({pending:'待定',in_progress:'进行中',pre_review:'预审',submitted:'已提交'})[period.phase];
    const scenes={progress:'日常跟进',milestone:'阶段性交付',final:'最终交付'};
    const scene=String(period.scene||'').split(' / ').map(s=>scenes[s]||s).join(' / ');
    node(head,'p',[phase||period.phase,scene,period.round&&'第 '+period.round+' 轮',period.status].filter(Boolean).join(' · '),'muted');
    const evidence=node(section,'p','','muted');
    const requests=String(period.request_floor||'').split(' / ').map(n=>['申请',n]);
    for(const [label,n] of [...requests,['最新',period.floor]]){
      if(!/^[1-9]\d*$/.test(n)||!/^[1-9]\d*$/.test(topic))continue;
      if(evidence.childNodes.length)evidence.append('　');
      const link=node(evidence,'a',label+' #'+n);
      link.href='https://talk.nervos.org/t/'+topic+'/'+n;
      link.target='_blank';link.rel='noopener noreferrer';
    }
    node(section,'p','原决议　'+[period.decision||'未确认',amountLabel(period)].filter(Boolean).join(' · '));
    if(!period.opinions.length)node(section,'p','暂无委员意见','muted');
    for(const op of period.opinions){
      const vote=node(section,'div','','cr-vote');
      node(vote,'strong',op.username+'　'+(op.decision||'仅留言'));
      node(vote,'div',localStamp(op.updated_at),'muted');
      if(op.origin_week)node(vote,'p','沿用 '+op.origin_week+' 期意见，不重复计票。','muted');
      const amount=amountLabel(op,true);
      if(amount)node(vote,'p',amount,'cr-check');
      if(op.note){
        const detail=node(vote,'details','');
        node(detail,'summary','委员原话');
        node(detail,'p',op.note);
        detail.open=op.note.length<=220;
      }
    }
  }
  function reconcile(fromMinutes=false){
    if(fromMinutes&&window.SparkMinutes?.editing?.()){
      toast('请先保存或关闭正在编辑的纪要，再核对跨周评审。',true);
      return;
    }
    const selectedWeek=fromMinutes&&window.SparkMinutes?.currentWeek?.()?.week;
    const following=selectedWeek&&day(selectedWeek,7);
    const defaultWeek=following&&following<=model.week&&state.weeks?.some(w=>w.week===following)?
      following:model.week;
    request++;
    const owner=dialog=node(document.body,'dialog','','cycle-reconcile');
    owner.setAttribute('aria-label','跨周评审归并');
    const heading=node(owner,'div','','cr-heading');
    node(heading,'h3','跨周评审归并');
    const close=button(heading,'关闭',()=>owner.close());
    const tools=node(owner,'div','','cr-tools');
    const pairs=node(tools,'select','');
    pairs.setAttribute('aria-label','相邻评审期');
    const search=node(tools,'input','');
    search.type='search';search.placeholder='搜索项目或 Topic ID';
    search.setAttribute('aria-label',search.placeholder);
    const reload=button(tools,'刷新核对',()=>load());
    const notice=node(owner,'div','','cr-notice');
    const main=node(owner,'div','','cr-main');
    const list=node(main,'div','','cr-list');
    list.setAttribute('role','group');list.setAttribute('aria-label','项目列表');
    const details=node(main,'div','','cr-details');
    let preview,selected='',busy=false,changed=false,stale=false;
    const tone=item=>item.review_required?'cr-check':item.can_merge?'cr-active':'cr-locked';
    function message(text,error=false){
      notice.setAttribute('role',error?'alert':'status');
      notice.textContent=text;
    }
    function lock(value,saving=false){
      busy=value;
      for(const control of [pairs,search,reload])control.disabled=value;
      close.disabled=saving;
      main.inert=value;
      main.setAttribute('aria-busy',String(value));
    }
    function showDetails(item){
      details.replaceChildren();details.scrollTop=0;
      if(!item){
        node(details,'p',preview.items.length?'没有符合条件的项目。':'所选两期没有可核对的项目。','muted');
        return;
      }
      const key='#'+item.topic_id;
      node(details,'h4',key+' '+item.title);
      const status=node(details,'div','','cr-status');
      node(status,'strong',item.state,tone(item));
      node(status,'span',item.reason);
      const lateRound=item.mode==='late_round',continuing=item.mode==='continue';
      if(item.material_at)node(details,'p','新材料发布于 '+localStamp(item.material_at),'muted');
      if(item.can_merge&&lateRound)node(details,'p',
        '新楼层属于原期。归回后独立评审，原轮意见和决议留在原轮。','cr-check');
      if(item.can_merge&&continuing)node(details,'p',
        '后期没有新增表决。继续使用原期的评审轮次和已有意见。','cr-check');
      if(item.affected_drafts)node(details,'p','涉及 '+item.affected_drafts+' 份草稿，请到审阅队列核对内容。','cr-check');
      if(item.review_required)node(details,'p',item.can_merge?
        '归并后请先复核，再继续起草。':'核对新增意见后再起草。','cr-check');
      const columns=node(details,'div','','cr-columns');
      showPeriod(columns,item.periods[0],preview.previous,'原期',item.topic_id);
      showPeriod(columns,item.periods[1],preview.week,'后期',item.topic_id);
      if(stale)return;
      const actions=node(details,'div','','cr-buttons');
      function confirmAction(action,label,explanation){
        actions.hidden=true;
        const pane=node(details,'div','','cr-confirm');
        node(pane,'strong',key+' '+label);
        node(pane,'p',explanation);
        node(pane,'p','只处理当前项目。不会复制表决、更改付款或自动发帖。');
        const buttons=node(pane,'div','','cr-buttons');
        const cancel=button(buttons,'返回核对',()=>{
          if(stale){
            showDetails(item);reload.focus();return;
          }
          pane.remove();actions.hidden=false;actions.firstElementChild?.focus();
        });
        const body={week:preview.week,topic_id:item.topic_id,revision:item.revision,action};
        button(buttons,label,()=>load(body),action==='undo'?'cr-undo':'primary');
        cancel.focus();
        pane.scrollIntoView({block:'nearest'});
      }
      if(item.can_merge){
        if(lateRound)button(actions,'归回原期另开一轮',()=>confirmAction('merge','确认归回并另开一轮',
          '将新材料归回 '+preview.previous+' 期，另开一轮评审。原轮的表决和决议不会带入新轮。'),'primary');
        else if(continuing)button(actions,'继续原期评审',()=>confirmAction('merge','确认继续原期评审',
          '后期没有新增表决。回到 '+preview.previous+' 期原轮次继续评审，后期不再重复待办。'),'primary');
        else button(actions,'归并至原期',()=>confirmAction('merge','确认归并',
          '将 '+preview.week+' 期的同一事项归入 '+preview.previous+' 期，后期不再重复待办。每位委员只计最近一次有效意见。'),'primary');
      }
      if(item.can_review)button(actions,'复核新增意见',()=>confirmAction('review','确认保留原决议',
        '请确认已核对两期意见，同意保留原决议及金额。如需修改，请在原期纪要中另行处理。'),'primary');
      if(item.can_undo)button(actions,'撤销归并',()=>confirmAction('undo','确认撤销归并',
        '解除两期的归并关系。撤销后请分别核对原期与后期的评审状态。'),'cr-undo');
    }
    function showList(){
      const q=search.value.trim().toLowerCase();
      const rows=preview.items.filter(r=>('#'+r.topic_id+' '+r.title).toLowerCase().includes(q));
      const active=rows.find(r=>r.topic_id===selected)||rows[0];
      if(active)selected=active.topic_id;
      list.replaceChildren();
      node(list,'div','项目 '+rows.length+' / '+preview.items.length,'muted');
      for(const item of rows){
        const b=button(list,'',()=>{
          if(item.topic_id===selected)return;
          selected=item.topic_id;
          list.querySelector('[aria-current=true]')?.removeAttribute('aria-current');
          b.setAttribute('aria-current','true');showDetails(item);
        });
        if(item===active)b.setAttribute('aria-current','true');
        node(b,'strong','#'+item.topic_id+' '+item.title);
        node(b,'span',item.state,tone(item));
      }
      showDetails(active);
      list.querySelector('[aria-current=true]')?.scrollIntoView({block:'nearest'});
    }
    async function load(body){
      if(busy)return;
      const target=body?.week||pairs.value||defaultWeek;
      lock(true,!!body);message(body?'正在保存…':'正在核对两期记录…');
      try{
        const result=body?await api(reconcileURL,{method:'POST',body:JSON.stringify(body)},false):
          await api(reconcileURL+'?week='+encodeURIComponent(target));
        if(!owner.open)return;
        const mode=body&&preview.items.find(i=>i.topic_id===body.topic_id)?.mode;
        const merged=mode==='late_round'?'已归回原期并另开一轮':mode==='continue'?'已回到原期继续评审':'已归并';
        if(preview?.week!==result.week){search.value='';selected=''}
        preview=result;stale=false;
        pairs.replaceChildren(...result.weeks.map(w=>new Option(pairLabel(w),w,false,w===result.week)));
        showList();
        message(body?('#'+body.topic_id+' '+({merge:merged,review:'已复核',undo:'已撤销归并'})[body.action]):'');
        if(body){
          changed=true;
          await refreshRecords(fromMinutes?'meetings':'meeting-items');
        }
      }catch(err){
        if(preview)pairs.value=preview.week;
        message((err.message||'请求未完成')+'。请刷新核对后再操作。',true);
        // A stale confirmation must not silently resubmit against a later version.
        if(body)details.querySelector('.cr-confirm button:last-child')?.setAttribute('disabled','');
        if(body||[401,403,409].includes(err.status)){
          stale=true;
          if(!body)details.querySelectorAll('.cr-buttons').forEach(line=>line.remove());
        }
      }finally{
        lock(false);
        if(!preview)pairs.disabled=search.disabled=true;
      }
    }
    pairs.onchange=()=>load();
    search.oninput=showList;
    owner.oncancel=event=>{if(close.disabled)event.preventDefault()};
    owner.onclose=()=>{owner.remove();if(changed)refresh()};
    owner.showModal();
    load();
  }
  function draw(){
    if(!model)return;
    const rows=model.periods;
    const e=rows.find(x=>x.week===week)||rows.find(x=>x.week===model.meeting_week)||rows[0];
    week=e.week;
    const r=model.rule;
    settings.hidden=false;bar.hidden=false;
    settings.replaceChildren();bar.replaceChildren();
    const info=node(settings,'div','');
    node(info,'h3','委员会例会');
    node(info,'span','每周'+names[r.weekday]+' '+r.clock+' 北京时间 · '+(r.lead?'会前 '+r.lead+' 分钟站内提醒':'不提醒')+' · 平时可随时异步评审','muted');
    if(model.can_manage)button(settings,'修改例会设置',defaults);
    const line=node(bar,'div','','cycle-line');
    const picker=node(line,'select','');picker.setAttribute('aria-label','会议所属评审期');
    rows.forEach(x=>picker.add(new Option((x.week===model.week?'本期 ':'原期 ')+range(x),x.week,false,e.week===x.week)));
    picker.onchange=()=>{week=picker.value;draw()};
    node(line,'b',states[e.status],e.status==='soon'?'cycle-soon':'');
    const time=e.status==='finished'?e.finished_at:e.started_at;
    node(line,'span',time?new Date(time).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})+' 北京时间':
      (e.status==='cancelled'?'原定 ':'')+e.planned.replace('T',' ')+' 北京时间','muted');
    if(model.can_manage&&!['live','finished'].includes(e.status)){
      const actions=node(bar,'div','','cycle-line');
      button(actions,e.status==='cancelled'?'重新安排':'调整会议时间',()=>edit(e,'reschedule'));
      if(e.status!=='cancelled')button(actions,'临时取消会议',()=>edit(e,'cancel'));
      if(e.changed||e.status==='cancelled')button(actions,'恢复例会时间',()=>edit(e,'restore'));
      button(actions,'结束本期评审',()=>edit(e,'finish'));
    }
    const other=rows.slice(1).filter(x=>x.week!==week && x.status!=='finished' && (x.keep?.length || x.changed || x.status==='cancelled'));
    if(other.length)button(bar,'查看原期安排 · '+range(other[0]),()=>{week=other[0].week;draw()},'cycle-prev');
    const allowed=!!(model.can_manage&&model.can_reconcile);
    if(minutesButton){
      minutesButton.hidden=!allowed;
      minutesButton.onclick=allowed?()=>reconcile(true):null;
    }
    if(allowed)button(bar,'跨周评审归并',()=>reconcile(),'cycle-reconcile-open');
    for(const item of rows.filter(x=>x.status==='soon'&&r.lead)){
      const key='spark-meeting-reminder-'+item.revision;
      try{if(sessionStorage.getItem(key))continue;sessionStorage.setItem(key,'1')}catch{}
      toast('委员会例会即将开始 · '+item.planned.replace('T',' ')+' 北京时间');
    }
  }
  async function refresh(){
    if(!state?.session || isGuest() || pending || dialog?.open)return;
    const id=++request;
    try{const next=await api(url);if(id!==request)return;
      if(model&&model.week!==next.week)week='';
      if(model&&JSON.stringify(next)===JSON.stringify(model))return;
      model=next;draw()
    }catch(err){
      if(id!==request)return;
      if(minutesButton)minutesButton.hidden=true;
      model=null;bar.hidden=false;bar.textContent='日程暂未同步，异步评审仍可使用。';
      button(bar,'重试',refresh);settings.hidden=true
    }
  }
  window.SparkCalendar={refresh,selected:()=>model?week:undefined};
  document.querySelectorAll('[data-view="settings"],[data-view="meetings"],[data-view="meeting-items"]').forEach(e=>e.addEventListener('click',refresh));
  window.addEventListener('focus',refresh);
  setInterval(()=>{if(!document.hidden)refresh()},60000);
  refresh();
})();
