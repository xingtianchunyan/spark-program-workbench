/* Route weekly resolutions through the standard draft planner and review queue. */
(() => {
  'use strict';
  const post=(path,body)=>api(path,{method:'POST',body:JSON.stringify(body)});
  const report=message=>{
    progress=message;
    window.dispatchEvent(new CustomEvent('spark-draft-progress',{detail:{message,sessionId}}));
  };
  let dirty=false,progress='',queue=Promise.resolve(),outstanding=0,sessionId='';
  let complete=0,attention=0,skipped=0;
  const pending=new Set();
  const pane=$('#meetingEditor');
  const onEdit=e=>{
    if(e.target.closest('#meetingSource')||dirty)return;
    dirty=true;window.SparkEdits?.sync();
    if(currentWeek()){
      message.textContent='原纪要有未保存的修改，请先保存或放弃修改。';
      draw();
    }
  };
  pane.addEventListener('input',onEdit);
  pane.addEventListener('change',onEdit);
  $('#addResolution').addEventListener('click',onEdit);
  function status(){
    const pieces=['已起草 '+complete+' 项'];
    if(skipped)pieces.push('已跳过 '+skipped+' 项');
    if(attention)pieces.push('待核对 '+attention+' 项，请打开批量起草清单');
    if(outstanding)pieces.push('后台处理中');
    report(pieces.join(' · '));
  }
  async function stillHost(room){
    const current=await api('/api/live-meeting');
    return current.active&&current.session_id===room.session_id&&
      current.host===current.member&&current.host==='xingtianchunyan';
  }
  async function generate(room,topics){
    if(!await stillHost(room))return;
    const result=await post('/api/ai/meeting-drafts/plan',{
      meeting_id:room.meeting_id,template:AUTO_ROLE_TEMPLATE,only_topics:topics
    });
    for(const row of result.items){
      if(!topics.includes(String(row.topic_id))||row.action==='skip'){skipped++;continue}
      // Never infer payments, grant terms or an override of an existing draft.
      if(row.action!=='generate'||!row.selected||row.needs_review||row.requires_confirmation||
         row.budget||['通过','有条件通过','同意拨款','通过评审 + 同意拨款','暂无沟通','通过并结项','部分通过并结项'].includes(row.decision)||
         row.draft_situation?.request?.ids?.includes('payment')){
        attention++;continue;
      }
      if(!await stillHost(room))return;
      try{
        const snapshot=row.committee_opinions;
        const data=await post('/api/ai/draft',{
          template:row.template,topic_url:row.main_post_url,
          meeting_id:result.meeting_id,resolution_index:row.resolution_index,
          resolution_fingerprint:row.resolution_fingerprint,match_reason:row.match_reason,
          opinion_week:room.week,opinion_fingerprint:snapshot?.fingerprint||'',approval_preview:true
        });
        if(data.draft_id){complete++;await loadReviewBadge()}else attention++;
      }catch{attention++}
      status();
    }
  }
  function prepare(room){
    if(room.host!=='xingtianchunyan'||room.member!==room.host)return;
    if(room.session_id!==sessionId){
      complete=attention=skipped=0;
      sessionId=room.session_id;
      pending.clear();
    }
    const ids=room.finishedTopic?[room.finishedTopic]:room.review_topics||[];
    const topics=ids.filter(id=>!pending.has(id));
    if(!topics.length)return;
    topics.forEach(id=>pending.add(id));
    outstanding++;status();
    // Serialize requests, while the host can immediately continue the discussion.
    queue=queue.then(()=>generate(room,topics)).catch(()=>{attention+=topics.length})
      .finally(()=>{outstanding--;status()});
    return queue;
  }
  const selected=new Map(),results=new Map();
  const editor=$('#meetingEditor'),source=$('#meetingSource');
  const message=$('#weeklyMessage'),generateButton=$('#weeklyGenerate');
  const exportButton=$('#exportMeetingMd'),copyButton=$('#copyWeekMd');
  const copyDialog=$('#weekCopyDialog'),copyText=$('#weekCopyText');
  let activeWeek='',busy=false,checking=false,exporting='',editorId='';
  const currentWeek=()=>state?.weeks?.find(w=>w.week===activeWeek);
  const mainRows=week=>week.rows.filter(row=>!MinutesTable.isPrior(row));
  const eligible=row=>row.selectable&&!MinutesTable.isPrior(row)&&
    !['success','unknown'].includes(results.get(row.key)?.status);
  const identity=row=>({key:row.key,revision:row.revision});
  const meetingById=id=>(state.meetings||[]).find(m=>String(m.id)===String(id));

  function controls(){
    renderMeetingActions(busy);
    const week=currentWeek();
    if(!week)return;
    const rows=mainRows(week),count=rows.filter(eligible).length;
    $('#weeklyAll').textContent=count&&count===selected.size?'取消全选':'全选可起草';
    $('#weeklyAll').disabled=!canDraftMinutes()||busy||!count||dirty;
    generateButton.textContent=busy?'正在起草…':'批量生成草稿（'+selected.size+'）';
    generateButton.disabled=!canDraftMinutes()||busy||!selected.size||dirty;
    $('#weeklyRefresh').disabled=busy;
    copyButton.disabled=exportButton.disabled=dirty||busy||!!exporting;
    copyButton.textContent=exporting==='copy'?'正在复制…':'复制整周纪要 (MD)';
    exportButton.textContent=exporting==='download'?'正在下载…':'下载完整 .md';
    const range=reviewWeekLabel(week.week)+' 的全部已保存纪要，含委员原话和内部备注，无需勾选';
    const warning='请先保存或放弃原纪要的修改';
    copyButton.title=dirty?warning:'复制 '+reviewWeekLabel(week.week)+' 的简版决议纪要，仅含项目、决议与说明，不含链接、委员原话和内部备注';
    exportButton.title=dirty?warning:'下载 '+range;
    $('#weeklyReview').disabled=busy;
    const replies=rows.filter(r=>r.needs_reply).length;
    $('#weeklyCounts').textContent=rows.length+' 项 · '+count+' 项可起草 · '+
      rows.filter(r=>r.status==='待核对').length+' 项待核对'+(replies?' · '+replies+' 项需回复':'');
    for(const item of $('#meetingList').querySelectorAll('button'))item.disabled=busy;
    editor.inert=busy;
    $('#discardMeeting').hidden=!dirty;

  }

  function draw(){
    const week=currentWeek();
    if(!week)return;
    controls();
    MinutesTable.render($('#weeklyTable'),week,state.records||[],{
      canEdit:canEditMinutes(),canDraft:canDraftMinutes(),
      busy:busy||dirty,selected,results,
      onSelect(row,checked){
        if(checked)selected.set(row.key,row.revision);
        else selected.delete(row.key);
        controls();
      },
      onDirty(value){checking=value},
      onHistory(row, round){openHistoryDraft(week, row, round)},
      async onEdit(row, fields){
        const result=await post('/api/weekly-minutes/edit',{week:week.week,...identity(row),...fields});
        selected.delete(row.key);results.delete(row.key);
        if(result.meeting_id)currentMeeting=String(result.meeting_id);
        message.textContent=fields.project+(result.memo?' 的内部备注已保存，决议状态未变。':' 的纪要已保存。');
        await refreshRecords('meetings');
      },
      async onSuggest(row){
        const result=await post('/api/weekly-minutes/suggest',{week:week.week,...identity(row)});
        return result.text;
      },
      async onConfirm(row,fields){
        await post('/api/weekly-minutes/confirm',{week:week.week,...identity(row),...fields});
        selected.delete(row.key);results.delete(row.key);
        message.textContent=row.project+(fields.decision==='待定论'?' 的阶段性回复已确认，仍待定论。':' 的决议已确认，委员原话已保留。');
        await refreshRecords('meetings');
      }
    });
  }

  function editSource(id){
    const m=meetingById(id);
    if(!m)return;
    if(dirty&&editorId!==String(id)&&!confirm('原纪要有未保存的修改，仍要切换吗？')){
      source.value=editorId;return;
    }
    const preserve=dirty&&editorId===String(id);
    source.value=currentMeeting=editorId=String(id);
    renderMeetingEditor(m,preserve);
    editor.open=true;
    draw();
    $('#meetingTitle').focus();
  }
  source.onchange=()=>editSource(source.value);

  function chooseWeek(week){
    if(busy||checking)return;
    if(week.week===activeWeek)return;
    if(dirty&&!confirm('当前纪要有未保存的修改，仍要切换吗？'))return;
    dirty=false;window.SparkEdits?.sync();currentMeeting=week.meeting_ids[0]||'';
    activeWeek='';render(false,week.week);
  }

  function render(preserve=false,requested=''){
    const weeks=state.weeks;
    const byId=weeks.find(w=>w.meeting_ids.includes(String(currentMeeting)));
    const week=weeks.find(w=>w.week===requested)||(busy&&currentWeek())||byId||currentWeek()||weeks[0];
    if(dirty&&editorId&&String(currentMeeting)===editorId&&
        (!byId||byId.week!==activeWeek||!meetingById(editorId))){
      renderMeetingActions(busy);
      message.textContent='原纪要已被移除或移动，输入仍保留。请复制修改后再放弃本地编辑。';
      return;
    }
    const changed=activeWeek!==week?.week;
    if(changed){
      selected.clear();results.clear();activeWeek=week?.week||'';
      editor.open=false;message.textContent='';
    }
    window.SparkCalendar?.minutesSchedule?.();
    const list=$('#meetingList');list.replaceChildren();
    $('#weeklyPanel').hidden=!week;
    const aiStatus=$('#weeklyAIStatus');
    aiStatus.hidden=!week||!canDraftMinutes()||!hasAIProviders();
    aiStatus.textContent=aiStatus.hidden?'':'起草使用'+aiSummary(effectiveAI());
    const tools=$('#weeklyPanel .week-tools');
    if(exportButton.parentElement!==tools)copyButton.after(exportButton);
    if(!week){
      renderMeetingActions(busy);
      list.innerHTML=empty('暂无会议');editor.hidden=true;currentMeeting=editorId='';dirty=false;return;
    }
    for(const w of weeks){
      const btn=document.createElement('button');
      btn.dataset.week=w.week;btn.classList.toggle('active',w===week);
      btn.setAttribute('aria-pressed',String(w===week));
      const heading=document.createElement('strong'),detail=document.createElement('small');
      heading.textContent=reviewWeekLabel(w.week);
      const rows=mainRows(w);
      detail.textContent=rows.length+' 项 · '+rows.filter(r=>r.selectable).length+' 项可起草';
      btn.append(heading,document.createElement('br'),detail);
      btn.onclick=()=>chooseWeek(w);list.append(btn);
    }
    // A redraw is not a read-back. Only a fresh server row can resolve a
    // missing receipt or re-enable a draft explicitly deleted in the queue.
    for(const row of week.rows){
      const previous=results.get(row.key);
      if(!previous?.row||previous.row===row)continue;
      if(!row.selectable||MinutesTable.isPrior(row))results.delete(row.key);
      else if(previous.row.revision!==row.revision){
        results.set(row.key,{row,message:'起草依据已变化，请刷新核对后重新勾选。'});
      }else if(previous.status==='unknown'){
        results.set(row.key,{row,status:'error',message:previous.detail+' · 暂未查到本期草稿，请核对后重试。'});
      }else if(previous.status==='success'&&!busy)results.delete(row.key);
    }
    const before=selected.size;
    const revisions=new Map(week.rows.filter(eligible).map(row=>[row.key,row.revision]));
    for(const [key,revision] of selected)if(revisions.get(key)!==revision)selected.delete(key);
    if(before!==selected.size&&!busy)message.textContent='已取消勾选发生变化的条目，请重新核对。';
    const dates=document.createElement('span');
    dates.textContent=reviewWeekLabel(week.week);
    $('#weeklyHeading').replaceChildren('委员会周纪要 · ',dates);
    if(week.session_summary){
      const info=document.createElement('small');
      info.className='muted';info.textContent=' · '+week.session_summary;
      $('#weeklyHeading').append(info);
    }
    const raw=week.meeting_ids.map(meetingById).filter(Boolean);
    const m=raw.find(x=>String(x.id)===String(currentMeeting))||raw[0];
    editor.hidden=!m||!canEditMinutes();
    currentMeeting=m?String(m.id):'';
    if(m){
      source.replaceChildren(...raw.map(x=>new Option((x.automatic?'自动汇总':'手动纪要')+' · '+x.date+' · '+x.title,x.id)));
      source.value=currentMeeting;
      $('#meetingSourceLabel').hidden=raw.length<2;
      renderMeetingEditor(m,!changed&&dirty&&editorId===currentMeeting);
      editorId=currentMeeting;
    }else{editorId='';dirty=false}
    draw();
  }

  $('#discardMeeting').onclick=()=>{
    if(!confirm('放弃尚未保存的修改？'))return;
    dirty=false;message.textContent='';render(false);window.SparkEdits?.sync();
  };
  $('#weeklyAll').onclick=()=>{
    const rows=currentWeek().rows.filter(eligible);
    if(selected.size===rows.length)selected.clear();
    else for(const row of rows)selected.set(row.key,row.revision);
    draw();
  };
  $('#weeklyRefresh').onclick=()=>{if(!dirty)message.textContent='';return refreshRecords('meetings')};
  $('#weeklyReview').onclick=()=>{
    reviewWeek=activeWeek;reviewCategory='';reviewQueueMode='pending';return openReviewQueue();
  };

  // The original opinion stays in its own round. Only the host's reviewed text
  // may enter a new draft, and the model is optional, even after a 401.
  async function openHistoryDraft(week,row,fromRound){
    if(!canEditMinutes()||!canDraftMinutes()||busy||dirty||checking)return;
    const owner=state.session, path='/api/weekly-minutes/history-draft';
    const anchor={week:week.week,topic_id:row.topic_id,...identity(row)};
    const request=async payload=>{
      checkSessionIdentity(owner,state?.session,path);
      if(currentWeek()?.week!==week.week)throw Error('已切换周次，请返回原期重新核对。');
      const result=await api(path,{method:'POST',body:JSON.stringify({...anchor,...payload})},false);
      checkSessionIdentity(owner,state?.session,path);
      return result;
    };
    checking=true;
    let data;
    try{
      data=await request({action:'list'});
      if(currentWeek()?.week!==week.week)throw Error('已切换周次，请返回原期重新核对。');
    }catch(error){checking=false;toast(error.message,true);return}
    const node=(tag,parent,cls,text)=>{
      const item=document.createElement(tag);
      if(cls)item.className=cls;
      if(text)item.textContent=text;
      parent.append(item);return item;
    };
    const dialog=node('dialog',document.body,'wm-dialog wm-history-draft');
    dialog.setAttribute('aria-label','历史意见起草');
    node('h3',dialog,'','历史意见起草');
    const panel=node('div',dialog,'wm-dialog-body');
    node('div',panel,'wm-meta',week.week+' 期 · 第 '+row.round+' 轮 · '+row.project);
    node('p',panel,'wm-hint',row.reminder_conflict ? row.reason : '历史意见只提供写作参考，不重新计票，不改变决议。');
    const picker=node('select',node('label',panel,'','选择历史意见'));
    picker.add(new Option('请选择一条意见',''));
    for(const {ref} of data.sources){
      const floor=ref.floor?' · 记录在 #'+ref.floor:'';
      const stamp=ref.at&&Number.isFinite(Date.parse(ref.at)) ? new Date(ref.at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+' 北京时间':'';
      picker.add(new Option('第 '+ref.round+' 轮 · '+ref.author+floor+' · '+stamp,ref.id));
    }
    const evidence=node('details',panel,'wm-history');
    node('summary',evidence,'','查看原意见（已过滤内部备注）');
    const source=node('div',evidence,'wm-text');
    const text=node('textarea',node('label',panel,'','补件回复正文（可编辑）'));
    text.rows=9;text.maxLength=16000;
    text.placeholder='选择意见后在本地生成初稿，请逐项核对事实、链接和措辞。';
    const link=node('input',node('label',panel,'','关联本轮「待补充说明」决议'));
    link.type='checkbox';link.parentElement.hidden=!data.can_link;
    const mode=node('div',panel,'wm-meta');
    const scope=()=>{mode.textContent=link.checked?'归入原期本轮补件决议，保存后进入审阅队列。':
      '独立沟通稿 · 保留原期决议和待办，不占用正式起草名额。'};
    scope();
    const foot=node('div',dialog,'wm-footer');
    const check=node('input',node('label',foot,'','已核对正文可公开，未包含内部意见或未确认的结论'));
    check.type='checkbox';check.parentElement.prepend(check);link.parentElement.prepend(link);
    const hint=node('div',foot,'wm-hint');hint.setAttribute('role','status');
    const controls=node('div',foot,'wm-actions');
    const cancel=node('button',controls,'','取消');
    const polish=node('button',controls,'','AI 润色正文');
    const save=node('button',controls,'primary','保存并入队');
    let active='',saved=false,working=false,modified=false;
    function redraw(){
      picker.disabled=link.disabled=check.disabled=cancel.disabled=working;
      text.readOnly=working||!active;
      save.disabled=polish.disabled=working||!active||!text.value.trim()||!check.checked;
    }
    function choose(){
      if(modified&&!confirm('切换意见会替换当前正文，确定继续？')){picker.value=active;return}
      active=picker.value;
      const match=data.sources.find(s=>s.ref.id===active);
      source.textContent=match?.text||'';
      evidence.hidden=!match;
      text.value=match?'感谢提交项目材料。为便于继续核对，请补充或说明以下事项。\n\n'+
        match.points+'\n\n请在原帖回复，方便我们继续评审。':'';
      check.checked=modified=false;hint.textContent='';redraw();
    }
    picker.onchange=choose;
    const matching=data.sources.filter(s=>String(s.ref.round)===String(fromRound));
    if(matching.length===1)picker.value=matching[0].ref.id;
    choose();
    text.oninput=()=>{modified=true;check.checked=false;redraw()};
    check.onchange=redraw;
    link.onchange=()=>{scope();check.checked=false;redraw()};
    dialog.oncancel=event=>{
      if(working||(modified&&!confirm('放弃未保存的补件草稿？')))event.preventDefault();
    };
    dialog.onclose=()=>{checking=false;dialog.remove()};
    cancel.onclick=()=>{if(!modified||confirm('放弃未保存的补件草稿？'))dialog.close()};
    async function submit(action){
      if(working||!active||!check.checked||saved)return;
      if(action==='polish'&&!confirm('只把上方正文发给当前 AI 服务润色。请确认没有内部信息。'))return;
      working=true;redraw();
      hint.textContent=action==='polish'?'正在润色…':'正在保存…';
      try{
        const payload={action,source_id:active,content:text.value,checked:true};
        if(action==='save')payload.link=link.checked;
        const result=await request(payload);
        if(action==='polish'){
          text.value=result.content;modified=true;check.checked=false;
          hint.textContent='请重新核对润色结果。未保存、未发布。';return;
        }
        saved=true;
        if(result.linked)selected.delete(row.key);
        results.delete(row.key);
        dialog.close();
        const msg=result.linked?'补件稿已进入审阅队列。':'独立沟通稿已入队，原决议和待办保留。';
        message.textContent=msg;toast(msg);
        await refreshRecords('meetings');await loadReviewBadge();
      }catch(error){
        if(saved)toast('稿件已保存，请刷新审阅队列。',true);
        else hint.textContent=error.message+(action==='polish'?' 原文已保留，可直接保存并入队。':'');
      }finally{working=false;redraw()}
    }
    polish.onclick=()=>submit('polish');
    save.onclick=()=>submit('save');
    dialog.showModal();
  }

  async function draftOne(week,row,options,isCurrent){
    const selection={week:week.week,minutes_selection:[identity(row)]};
    const plan=await post('/api/ai/meeting-drafts/plan',{
      meeting_id:row.meeting_id,template:AUTO_ROLE_TEMPLATE,...selection
    });
    const item=plan.items[0];
    if(plan.meeting_id!==row.meeting_id||plan.items.length!==1||item.resolution_index!==row.resolution_index||
       item.resolution_fingerprint!==row.resolution_fingerprint)throw new Error('起草依据已变化，请刷新纪要');
    if(item.action!=='generate'||!item.selected||item.requires_confirmation||item.needs_review){
      throw new Error(item.error||item.warnings?.join(' · ')||item.match_reason||'请到 AI 起草页核对材料');
    }
    if(String(item.topic_id)!==row.topic_id)throw new Error('主帖与勾选项不一致');
    const payload={...meetingDraftPayload(item,options,plan),...selection};
    if(MinutesTable.isFinalCompletion(row))payload.notice_format='short';
    if(!isCurrent())return null;
    try{
      const result=await requestReplyDraft(payload,isCurrent);
      if(result===null)return null;
      const basis=result?.draft_basis;
      if(!result?.content?.trim()||!result.draft_id||String(result.topic_id)!==row.topic_id||
         basis?.meeting_id!==row.meeting_id||basis?.resolution_index!==row.resolution_index)
        throw new Error('未收到匹配的入队回执');
      return result;
    }catch(error){
      // The plan never writes. Once generation starts a dropped response
      // alone cannot tell us whether the transaction committed.
      error.unknown=!error.status||error.status>=500;
      throw error;
    }
  }

  generateButton.onclick=async()=>{
    if(dirty||busy||!canDraftMinutes())return;
    if(meetingDraftBusy||$('#generateDraft').dataset.running||outstanding){
      toast('另有起草任务进行中，请稍后再试。');return;
    }
    const week=currentWeek(),options=draftGenerationOptions();
    const session=captureReadSession(),isCurrent=()=>session()&&canDraftMinutes()&&activeWeek===week.week;
    // A temporary model chosen in the single-post editor must not override
    // the saved configuration for the weekly batch.
    delete options.provider;
    delete options.model;
    const rows=week.rows.filter(row=>eligible(row)&&selected.get(row.key)===row.revision);
    if(!rows.length)return;
    busy=meetingDraftBusy=true;window.SparkEdits?.sync();renderMeetingDraftPlan();
    let done=0,failed=0,cancelled=0;
    const uncertain=[];
    try{
      // Plan each checked source separately. One stale item must not block the remaining week.
      for(const [i,row] of rows.entries()){
        message.textContent='正在生成 '+(i+1)+' / '+rows.length+' · '+row.project;
        results.set(row.key,{status:'working',message:'生成中'});draw();
        try{
          const draft=await draftOne(week,row,options,isCurrent);
          if(draft){
            done++;selected.delete(row.key);
            results.set(row.key,{row,status:'success',message:MinutesTable.isFinalCompletion(row)?'结项短回复已入队':'已入队'});
          }else{
            cancelled++;results.set(row.key,{row,status:'cancelled',message:'已取消'});
          }
        }catch(error){
          if(error.sessionChanged||error.status===401||error.status===403){
            results.delete(row.key);throw error;
          }
          const detail=error.message||'起草失败';
          if(error.unknown){
            uncertain.push(row.key);
            results.set(row.key,{row,status:'unknown',detail,message:detail+' · 请刷新纪要核对是否入队。'});
          }else{
            failed++;results.set(row.key,{row,status:'error',message:detail});
          }
        }
        if(!isCurrent())throw Error('登录身份或周次已变化');
      }
      await refreshRecords('meetings');
      if(!isCurrent())throw Error('登录身份或周次已变化');
      let pending=0,found=0;
      for(const key of uncertain){
        if(results.get(key)?.status==='error'){failed++;continue}
        selected.delete(key);
        // The new draft may belong to another writer. Do not claim it as our success.
        if(currentWeek().rows.some(row=>row.key===key&&row.status==='已起草'))found++;
        else pending++;
      }
      message.textContent='已进入审阅队列 '+done+' 项 · 失败 '+failed+' 项 · 取消 '+cancelled+' 项'+
        (found?' · 另查到本期已有草稿 '+found+' 项，无需重试。':'')+
        (pending?' · '+pending+' 项回执未确认，请核对审阅队列。':'');
      if(done||found||pending)await loadReviewBadge();
    }catch(error){
      selected.clear();
      if(error.sessionChanged||!isCurrent())results.clear();
      message.textContent=error.message+' · 已停止批量起草，请刷新后核对审阅队列。';
    }finally{
      busy=meetingDraftBusy=false;window.SparkEdits?.sync();draw();renderMeetingDraftPlan();
    }
  };

  function selectWeekText(){
    copyText.focus();
    copyText.select();
    copyText.scrollTop=0;
  }
  $('#selectWeekText').onclick=selectWeekText;
  copyDialog.onclose=()=>{
    copyText.value='';
    copyButton.focus({preventScroll:true});
  };
  copyButton.onclick=()=>exportWeek(currentWeek(),'copy');

  async function copyMinutes(text,label){
    if(navigator.clipboard?.writeText){
      try{
        await navigator.clipboard.writeText(text);
        toast('已复制 '+label+' 的简版决议纪要（Markdown）。');
        return;
      }catch{
        // Keep the user-selected text available when clipboard access is denied.
      }
    }
    $('#weekCopyTitle').textContent='手动复制 · '+label;
    copyText.value=text;
    copyDialog.showModal();
    selectWeekText();
  }

  async function exportWeek(selectedWeek,mode='download'){
    if(!selectedWeek||exporting||busy||checking||dirty)return;
    exporting=mode;
    controls();
    try{
      // Retrieve the latest saved version without replacing the editor, selection
      // or active week while a copy or download is in flight.
      if(mode==='copy'){
        const data=await api('/api/weekly-minutes/brief?week='+encodeURIComponent(selectedWeek.week));
        if(data.week!==selectedWeek.week||typeof data.markdown!=='string'||!data.markdown.trim())
          throw new Error('未取得所选周的简版纪要，请刷新后再试。');
        await copyMinutes(data.markdown,reviewWeekLabel(data.week));
      }else{
        const data=await api('/api/business-records');
        const week=data.weeks?.find(w=>w.week===selectedWeek.week);
        if(!week)throw new Error('所选周已无纪要，请刷新后再试。');
        downloadMinutes(markdown(week,data)+'\n','spark-minutes-'+week.week+'_'+week.end+'.md');
      }
    }catch(error){
      toast((mode==='copy'?'整周纪要复制失败，':'整周纪要导出失败，')+error.message,true);
    }finally{
      exporting='';
      controls();
    }
  }

  function markdown(week,data=state){
    const current=mainRows(week),prior=week.rows.filter(MinutesTable.isPrior);
    const records=new Map(data.records.filter(r=>r.week===week.week).map(r=>[String(r.topic_id),r]));
    // The visible table merges matching topic/round pairs. Keep every original
    // document in its own appendix, including conflicting or unlinked entries.
    const ids=new Set(week.meeting_ids);
    const originals=data.meetings.filter(m=>!m.automatic&&ids.has(String(m.id))&&reviewWeekKey(m.date)===week.week)
      .sort((a,b)=>String(a.date).localeCompare(String(b.date)));
    const lines=['# 委员会周纪要 · '+reviewWeekLabel(week.week),'',
      '> 仅供委员会内部使用。含委员原话和内部备注。','',
      '本周共 '+current.length+' 项，另附 '+originals.length+' 份原始纪要。'];
    if(week.session_summary)lines.push('',week.session_summary);
    const opinions=items=>{
      for(const item of items){
        const label=[item.username,voteLabel(item,'仅具体意见'),item.origin_week&&'沿用自 '+item.origin_week].filter(Boolean);
        lines.push('', '**'+minutesCell(label.join(' · '))+'**');
        if(item.note)lines.push('',minutesCell(item.note));
      }
    };
    function appendNotes(row){
      if(row.decision_saved_at)lines.push('','决议保存于 '+new Date(row.decision_saved_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})+' 北京时间');
      const rec=records.get(String(row.topic_id));
      const items=row.reopen_required?[]:row.past_round?
        rec?.past_rounds?.find(r=>String(r.number)===row.round)?.items:rec?.opinions;
      const name=minutesCell(row.project)+(row.round?' · 第 '+minutesCell(row.round)+' 轮':'');
      if(row.review_scene){
        lines.push('', '### '+name+' · '+minutesCell(MinutesTable.sceneNames[row.review_scene]));
        const fields={request_floor:'申请楼层',request_summary:'申请人诉求',checklist:'交付核验',
          grant_source:'立项依据',grant_usd:'立项总额（USD）',grant_ckb:'立项总量（CKB）',
          paid_ckb:'此前已付（CKB）',reserved_ckb:'此前已批未付（CKB）',payout_ckb:row.settlement_receipt?'本次已发放尾款（CKB）':'本次批准（CKB）',
          follow_up:'后续要求',internal_note:'内部备注'};
        for(const [key,label] of Object.entries(fields)){
          if(row[key])lines.push('',label+' · '+minutesCell(row[key]));
        }
        if(row.settlement_receipt)lines.push('', '尾款交易 · '+minutesCell(row.settlement_receipt.tx_hash));
      }
      if('memo' in row)lines.push('', '### '+name+' · 内部备注','',
        [minutesCell(row.memo),row.memo_budget&&'待核预算 '+minutesCell(row.memo_budget),
         minutesLink(row.memo_talk_url)].filter(Boolean).join(' · '));
      if(items?.length){
        lines.push('','### '+name+' · 委员原始意见');
        opinions(items);
      }
    }
    for(const group of MinutesTable.groups(current)){
      const table=resolutionMarkdown(group.rows,r=>{
        const choice=r.decision||MinutesTable.decisionLabel(r);
        return choice==='—'||r.status.startsWith(choice)?r.status:choice+'（'+r.status+'）';
      });
      lines.push('','## '+group.title,'',table);
      group.rows.forEach(appendNotes);
    }
    if(prior.length)lines.push('', '## 此前已发布的补录与备注（'+prior.length+'）');
    for(const row of prior){
      const pub=row.prior_publication;
      lines.push('', '### '+minutesCell(row.project),'',pub.reply_week+' 当周','',resolutionMarkdown([row]));
      if(/^\d+$/.test(row.topic_id)&&/^\d+$/.test(pub.floor))lines.push('','https://talk.nervos.org/t/'+row.topic_id+'/'+pub.floor);
      appendNotes(row);
    }
    // A manual resolution can supersede a recorded ballot. Retain earlier
    // versions once per topic without presenting them as current decisions.
    const seen=new Set();
    let wroteHistory=false;
    for(const row of [...current,...prior]){
      const id=String(row.topic_id),rec=records.get(id);
      if(!rec?.history?.length||seen.has(id)||row.reopen_required)continue;
      seen.add(id);
      const known=[rec.opinions,...(rec.past_rounds||[]).map(r=>r.items)].map(items=>JSON.stringify(items));
      const history=rec.history.filter(h=>h.summary||h.confirmed_by||rec.history.length>1||
        (h.opinions?.length&&!known.includes(JSON.stringify(h.opinions))));
      if(!history.length)continue;
      if(!wroteHistory){
        lines.push('','## 本周评审历史','','以下为评审时的记录，最终决议以汇总表为准。');
        wroteHistory=true;
      }
      lines.push('','### '+minutesCell(rec.title||row.project));
      for(const h of history){
        const details=[h.at,h.outcome||'待复核',MinutesTable.recordedReply(h),h.budget,h.confirmed_by&&'确认人 '+h.confirmed_by,h.summary];
        lines.push('',details.filter(Boolean).map(minutesCell).join(' · '));
        if(h.opinions?.length&&!known.includes(JSON.stringify(h.opinions)))opinions(h.opinions);
      }
    }
    if(originals.length){
      lines.push('','## 原始纪要','', '以下按日期收录手动及导入的原始记录，不重复计入本周项目数。');
      for(const m of originals)lines.push('',meetingMarkdown({...m,async_entries:[]},3));
    }
    return lines.join('\n');
  }
  async function open(room,action){
    if(action==='prepare')return prepare(room);
    if(action==='drafts'&&(meetingDraftBusy||$('#generateDraft').dataset.running||outstanding)){
      toast('起草任务仍在进行，请在完成后重新读取清单。');return;
    }
    const selected=room.meeting_id;
    const data=await api('/api/business-records');
    if(Array.isArray(data.weeks)&&window.MinutesTable){
      const week=data.weeks.find(w=>w.week===room.week||w.meeting_ids.includes(selected));
      if(!week){toast('本周尚无评审记录。');return}
      const same=activeWeek===week.week;
      if(busy||checking)return;
      if(!same&&dirty&&!confirm('当前纪要有尚未保存的修改，仍要切换吗？'))return;
      if(!switchView('meetings'))return;
      if(!same){dirty=false;window.SparkEdits?.sync()}
      Object.assign(state,data);
      render(same,week.week);
      if(action==='drafts'){
        message.textContent='勾选本周需要回复的项目后，点击「批量生成草稿」。';
        $('#weeklyPanel').scrollIntoView({block:'nearest'});
      }
      return;
    }
    const meeting=data.meetings.find(m=>m.id===selected&&m.automatic);
    if(!meeting){toast('本周尚未形成可查看的决议。');return}
    if(action==='minutes'&&dirty&&currentMeeting!==selected&&
        !confirm('当前纪要有尚未保存的修改，仍要切换吗？'))return;
    if(!switchView(action==='minutes'?'meetings':'draft'))return;
    state.meetings=data.meetings;
    state.records=data.records;
    if(action==='minutes'){
      const same=currentMeeting===selected;
      currentMeeting=selected;renderMeetings(same);return;
    }
    renderDraftOptions();
    if(!meeting.resolutions?.length){toast('本周没有需要另行回复的决议。');return}
    $('#draftMeeting').value=selected;
    $('#draftTemplate').value=AUTO_ROLE_TEMPLATE;
    resetDraftSituation();updateDraftAction();
    await loadMeetingDraftPlan();
    $('#meetingDraftPlan').scrollIntoView({block:'nearest'});
  }
  $('#draftWeeklyMinutes').onclick=()=>open({meeting_id:currentMeeting},'drafts')
    .catch(error=>toast(error.message,true));
  async function reviewSuggestion(item,onSaved){
    if(dirty||checking||busy||exporting)throw Error('请先完成当前纪要操作。');
    const data=await api('/api/business-records');
    const week=data.weeks.find(w=>w.week===item.week);
    const row=week?.rows.find(r=>r.topic_id===item.topic_id&&r.revision===item.version);
    if(!data.can_confirm_week||!row)throw Error('权限或纪要已变化，请重新读取后准备建议。');
    const record=data.records.find(r=>r.week===week.week&&String(r.topic_id)===row.topic_id);
    MinutesTable.editResolution(row,{
      title:'核对 AI 纪要建议 · '+reviewWeekLabel(week.week),
      context:{items:record?.opinions||[]},suggestedNote:item.note,
      onDirty:flag=>{checking=flag},
      async onSave(fields){
        const result=await post('/api/weekly-minutes/edit',{
          week:week.week,...identity(row),...fields,ai_suggestion:item.id
        });
        selected.delete(row.key);results.delete(row.key);
        onSaved();
        toast(result.memo?'已保存为内部备注，决议未变。':'已保存周纪要，原始表决和现有草稿未变。');
        await refreshRecords('meetings');
      }
    });
  }
  window.SparkMinutes={open,render,currentWeek,markdown,exportWeek,reviewSuggestion,progress:()=>progress,editing:()=>dirty||checking||busy,
    hasEdits:()=>dirty||busy,loaded:()=>{dirty=false;window.SparkEdits?.sync()}};
  // Workbench data can arrive before this script has loaded.
  if(state?.weeks&&window.MinutesTable)renderMeetings(true);
})();
