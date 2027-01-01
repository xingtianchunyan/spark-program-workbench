/* The server owns the agenda cursor. This tab follows only after a member joins. */
(() => {
  'use strict';
  const endpoint='/api/live-meeting', liaison='xingtianchunyan';
  const board=$('#view-meeting-items');
  const toolbar=$('#miRefresh').parentElement;
  const entry=document.createElement('div');
  entry.className='live-entry';
  entry.innerHTML='<button type="button" id="liveEnter" class="live-enter" disabled>会议模式</button>'+
    '<label class="live-opt"><input type="checkbox" class="check" id="liveLink" checked>联动原帖</label>'+
    '<label class="live-opt" hidden title="使用已配置的起草服务，可能消耗模型额度。待核对的项目仍需手动起草。">'+
    '<input type="checkbox" class="check" id="liveAuto">自动起草已就绪项目（可能计费）</label>'+
    '<span id="liveHint" role="status"></span>';
  toolbar.prepend(entry);
  const enter=$('#liveEnter'), hint=$('#liveHint'), auto=$('#liveAuto'), link=$('#liveLink');
  const strip=document.createElement('section'), mini=document.createElement('section');
  strip.className='live-strip';mini.className='live-strip live-mini';
  for(const item of [strip,mini]){
    item.setAttribute('aria-label','会议控制');item.hidden=true;
    item.addEventListener('click',e=>{
      const button=e.target.closest('[data-live-action]');
      if(button&&!button.disabled)operate(button.dataset.liveAction,button.ownerDocument);
    });
  }
  toolbar.after(strip);
  miDetailHeader.after(mini);
  const progress=document.createElement('span');
  progress.id='liveDraftProgress';progress.setAttribute('role','status');
  const content=document.createElement('div');
  content.className='live-main';
  strip.append(content,progress);
  let room=null, joined='', automatic=false, opening=false, navigating=false, switching=false;
  let blocked=false, warned='', timer=0, epoch=0, polling=false, pulseAgain=false;
  let draftShared=0, draftFollowing=false, decisionDialog=null, sceneDialog=null, followPause=false, lastBusy=false;
  let oldFocus='', ownFloat=false, scope=false, unbound=false, followBeforeReview=null;
  const joinedHere=()=>!!joined&&room?.active&&room.session_id===joined;
  const discussing=()=>joinedHere()&&room.phase==='discussion';
  const isHost=()=>joinedHere()&&room.host===room.member;
  const reviewing=()=>joinedHere()&&room.phase==='review';
  const locked=()=>discussing()&&!switching;
  const canSkip=()=>isHost()&&discussing()&&room.can_skip===true;
  const includesDraft=d=>!scope||!reviewing()||reviewWeek!==room.week||room.review_topics.includes(String(d.topic_id));
  const post=data=>api(endpoint,{method:'POST',body:JSON.stringify(data)});
  const guard=(action,s=room)=>({action,session_id:s.session_id,revision:s.revision});
  const text=(node,value)=>{if(node.textContent!==value)node.textContent=value};
  const memberName=id=>id==='zz_tovarishch'?'zz':id==='hanssen'?'Hanssen':id==='yixiu.ckbfans.bit'?'一休':id===liaison?'xingtian':id;
  const names=ids=>(ids||[]).map(memberName).join('、');
  const pendingOpinion=s=>!!s?.current&&meetingOpinionEdits.has(JSON.stringify(
    [s.member,s.week,String(s.current.topic_id),s.current.number]));
  const busy=()=>Boolean(window.SparkVoice?.busy()||pendingOpinion(room));
  const canFollowReview=()=>!reviewBusy&&!reviewDirty()&&!document.querySelector('dialog[open]')&&
    !window.SparkVoice?.busy()&&(!$('#view-meetings').classList.contains('active')||!window.SparkMinutes?.editing?.());
  const signedIn=()=>state?.session&&!isGuest();
  const onBoard=()=>board.classList.contains('active');
  const topicURL=id=>/^[1-9]\d{0,14}$/.test(String(id))?TALK_ORIGIN+'/t/'+id:'';
  const button=(name,label,cls='')=>'<button type="button" data-live-action="'+name+'" class="'+cls+'">'+esc(label)+'</button>';
  const setHTML=(node,html)=>{if(node._html!==html){node._html=html;node.innerHTML=html}};
  const storageKey='spark-meeting-link-talk';
  try{link.checked=localStorage.getItem(storageKey)!=='off'}catch{}
  link.onchange=()=>{try{localStorage.setItem(storageKey,link.checked?'on':'off')}catch{}};
  function markCurrent(){
    const id=discussing()?room.current?.topic_id:'';
    for(const row of miLists.querySelectorAll('.mi-item[data-topic]')){
      const here=row.dataset.topic===String(id);
      if(here)row.setAttribute('aria-current','step');else row.removeAttribute('aria-current');
      row.setAttribute('aria-disabled',String(!!id&&!here));
    }
  }
  // Board rows are rebuilt by filter changes, data refreshes and votes.
  new MutationObserver(markCurrent).observe(miLists,{childList:true,subtree:true});
  miLists.addEventListener('click',e=>{
    if(!locked()||!e.target.closest('.mi-item')||e.target.closest('a'))return;
    e.stopPropagation();
    if(!miDetailWindow){setMiFocus('detail');miDetailSlot.scrollIntoView({block:'nearest'})}
    if(e.target.closest('.mi-item').dataset.topic!==room.current.topic_id)toast('会议中跟随主持人，切换项目请先退出会议模式。');
  },true);
  function draw(){
    const active=joinedHere(), host=isHost(), talk=discussing();
    entry.hidden=!!active;strip.hidden=!active;mini.hidden=!active;
    entry.classList.toggle('live-on',Boolean(room?.active));
    enter.disabled=opening||unbound||!signedIn()||(!room&&!warned);
    text(enter,!room?'会议模式':room.active?(room.host===room.member?'继续主持':'加入会议'):'会议模式');
    auto.parentElement.hidden=room?.member!==liaison||room?.active;
    text(hint,warned||(!room?'正在同步会议…':room.active?memberName(room.host)+' 正在主持':room.member===liaison?'本周 · 自动主持':'本周 · 举手主持'));
    board.classList.toggle('live-running',!!talk);
    miDetailPanel.classList.toggle('live-locked',!!active);
    text(miDetailDetached.querySelector('p'),talk?'浮窗正跟随会议项目。':'详情已在浮窗中。点击其他项目可切换浮窗内容。');
    if(!active)return;
    const current=room.current, waiting=room.missing||[], pending=room.busy||[];
    const agendaInfo=talk?agendaNotice(miDetailsByTopic.get(String(current.topic_id))?.item,
      recordFor(current.topic_id,room.week)):null;
    const step=talk?(room.index+1)+' / '+room.queue.length+' · '+(MEETING_BUCKET_LABELS[current.bucket]||'项目'):'草稿审阅';
    const role=host?'主持中':'跟随 '+memberName(room.host);
    const controls=[
      talk&&host&&current.bucket==='in_progress'&&current.execution?button('scene','切换评审事项'):'',
      canSkip()?button('skip','跳过','live-skip'):'',
      talk&&host?button('next','确认评审完毕','primary'):'',
      talk&&blocked?button('talk','打开并联动原帖','live-retry'):'',
      talk&&!miDetailWindow?button('float','项目浮窗'):'',
      !host&&room.can_takeover?button('takeover','接替主持','live-retry'):'',
      !talk?button('review',followPause?'跟上主持人':'进入审阅','primary'):'',
      !talk&&room.member===liaison?button('drafts','批量起草'):'',
      !talk?button('minutes','周纪要'):''
    ].join('');
    const status=talk?[
      agendaInfo.label,
      window.MinutesTable.sceneNames[current.execution?.scene],
      '已表决 '+(3-waiting.length)+'/3',
      agendaInfo.optional?'可按需表决':waiting.length?'待 '+names(waiting):'',
      room.majority?'多数'+room.majority:'',
      room.budget_conflict?'拨款建议有分歧':'',
      pending.length?names(pending)+' 正在输入':''
    ].filter(Boolean).join(' · '):(followPause?'已暂停跟随，请先处理当前内容':scope?'当前仅显示本次会议的草稿':'决议已整理 · 可核对纪要后起草');
    const warning=[warned,room.stale?'轮次已变更，请暂缓本项':room.warning,blocked&&talk?'浏览器未能联动原帖，请点击打开。':''].filter(Boolean).join(' · ');
    const lead='<div class="live-lead"><b>'+esc(role)+'</b><strong>'+esc(step)+'</strong>'+
      (talk?'<progress max="'+room.queue.length+'" value="'+(room.index+1)+'" aria-label="会议进度"></progress>':'')+'</div>';
    const meta='<span class="live-status" role="status">'+esc(status)+'</span>';
    const notice=warning?'<div class="live-warning" role="alert">'+esc(warning)+'</div>':'';
    const end=host?button('end',talk?'提前结束':'结束会议','live-end'):button('leave','退出跟随');
    const skippedCount=(room.skipped?.length||0)+room.completed.filter(item=>item.skipped).length;
    const skipped=button('queue',skippedCount?'议程 · 已跳过 '+skippedCount+' 项':'查看议程');
    const title=talk?'<span class="live-topic">#'+esc(current.topic_id)+' '+esc(current.title)+'</span>':'';
    setHTML(content,'<div class="live-line">'+lead+title+'<div class="live-buttons">'+controls+skipped+end+'</div></div>'+meta+notice);
    setHTML(mini,lead+meta+'<div class="live-buttons">'+controls+(talk?'':end)+'</div>'+notice);

    for(const b of [...content.querySelectorAll('button'),...mini.querySelectorAll('button')]){
      b.disabled=navigating;
      if(b.dataset.liveAction==='skip')b.title='仅跳过当前项目，不改动意见、决议或纪要';
    }
  }
  function displayCard(s,open=true){
    const card=s.current,id=String(card.topic_id),detail=miDetailsByTopic.get(id);
    const label=MEETING_BUCKET_LABELS[card.bucket];
    const weekly=currentAgendaWeek===s.week?detail?.weekly:null;
    const item={...detail?.item,post_id:id,detailWeek:s.week,archived:false,
      execution:card.execution||detail?.item?.execution,
      title:detail?.item?.title||card.title||'Topic #'+id,url:topicURL(id)};
    miFollowTopic=null;
    switching=true;
    try{showMiDetail(item,label,weekly)}finally{switching=false}
    markCurrent();
    if(!miDetailWindow&&miLayout.dataset.focus!=='all')setMiFocus('detail');
    if(open&&link.checked)openTalk(id);
  }
  function openTalk(id){
    const base=topicURL(id);
    if(!base)return;
    const floor=room?.current?.topic_id===String(id)?room.current.focus_floor:0;
    const url=(!miFollowAvailable||miWindowScoped)&&Number.isSafeInteger(floor)&&floor>1?base+'/'+floor:base;
    blocked=false;
    try{
      if(miFollowAvailable)talkFollowMessage('open-topic',{url,reuse:true});
      else{
        // Reuse requires the extension to verify the tab still belongs to Talk.
        // Never retain an opener relationship to a cross-origin forum page.
        const tab=window.open('','_blank');
        if(!tab){blocked=true;return}
        tab.opener=null;
        tab.location.replace(url);
      }
    }catch{blocked=true}
    finally{draw()}
  }
  window.addEventListener('message',event=>{
    if(event.source===window&&event.origin===location.origin&&event.data?.source==='spark-talk-extension'&&
       event.data.type==='failed'&&event.data.request==='open-topic'&&discussing()){blocked=true;draw()}
  });
  // A host change or a poll can invalidate a dialog while a member is typing.
  // Keep the old fields available for copying, but never submit to the next item.
  function retireDialog(box){
    if(!box?.open)return;
    if(!window.SparkEdits?.dialogDirty(box)){box.close();return}
    box.querySelector('[role=alert]').textContent='会议已变化。输入仍保留，请复制后关闭并重新核对。';
    for(const field of box.querySelectorAll('input,textarea,select,button[type=submit]'))field.disabled=true;
    box.querySelector('.live-summary')?.setAttribute('hidden','');
  }
  function detach(){
    joined='';automatic=false;blocked=false;followPause=false;draftShared=0;
    text(progress,'');
    retireDialog(decisionDialog);retireDialog(sceneDialog);window.SparkVoice?.stop();window.SparkVoice?.session(null);
    if(ownFloat&&miDetailWindow&&!decisionDialog?.open&&!sceneDialog?.open)closeMiDetailWindow();
    ownFloat=false;
    if(oldFocus)setMiFocus(oldFocus);
    oldFocus='';
    if(followBeforeReview!==null){
      miFollowToggle.checked=followBeforeReview;
      followBeforeReview=null;
    }
    if(scope){
      scope=false;
      const selected=reviewDocument?.id||reviewList[reviewIndex]?.id;
      applyReviewWeekFilter();
      reviewIndex=Math.max(0,reviewList.findIndex(d=>d.id===selected));
    }
    markCurrent();updateMiFollow();followReviewDraft();draw();
  }
  function accept(value,followDraft=true){
    const previous=room, wasTalking=discussing();
    room=value;
    if(joined&&!joinedHere()){detach();toast('本次会议已结束。');return}
    if(!joinedHere()){draw();return}
    if(sceneDialog?.open&&(!isHost()||sceneDialog.dataset.token!==room.token)){
      retireDialog(sceneDialog);warned='评审信息发生变化，请重新核对评审事项。';
    }
    if(discussing()){
      const same=wasTalking&&previous?.current?.topic_id===room.current.topic_id&&
        previous.current.number===room.current.number&&previous.current.execution?.scene===room.current.execution?.scene&&
        previous.current.focus_floor===room.current.focus_floor&&
        previous.current.execution?.request_hash===room.current.execution?.request_hash;
      if(!same){
        if(wasTalking&&pendingOpinion(previous))warned='上一项有尚未提交的意见，已保留在原项目。';
        retireDialog(decisionDialog);updateMiFollow();
        displayCard(room,!wasTalking||previous.current.topic_id!==room.current.topic_id||
          previous.current.focus_floor!==room.current.focus_floor);
      }else if(previous.token!==room.token&&JSON.stringify(previous.opinions)!==JSON.stringify(room.opinions)&&
          !busy()&&!miDetailBody.contains(miDetailBody.ownerDocument.activeElement)){
        const refresh=miDetailBody.querySelector('.mi-reload-opinions');
        if(refresh&&!refresh.disabled)refresh.click();
      }
      if(same&&JSON.stringify(previous.current.execution?.update_agreement)!==
          JSON.stringify(room.current.execution?.update_agreement)){
        globalThis.MinutesTable?.refreshAgreement?.(miDetailBody,room.current.execution?.update_agreement,
          room.current.topic_id);
      }
    }else{
      // In review the selected draft owns the card, even if Talk is active
      // in a different window. Restore personal following only on departure.
      if(followBeforeReview===null){
        followBeforeReview=miFollowToggle.checked;
        miFollowToggle.checked=false;
        updateMiFollow();
      }
      if(wasTalking){
        window.SparkVoice?.stop();
        retireDialog(decisionDialog);markCurrent();
        refreshRecords('meeting-items');
      }
      if(followDraft&&!isHost()&&room.draft_id&&draftShared!==room.draft_id&&!draftFollowing){
        if(!canFollowReview())followPause=true;
        else if(!followPause)openReview(true);
      }
    }
    if(decisionDialog?.open&&(!isHost()||decisionDialog.dataset.token!==room.token)){
      const err=decisionDialog.querySelector('[role=alert]');
      err.textContent='评审信息已变化。请关闭后重新核对。';
      for(const el of decisionDialog.querySelectorAll('select,input,textarea,button[type=submit]'))el.disabled=true;
      decisionDialog.querySelector('.live-summary').hidden=true;
    }
    window.SparkVoice?.session(room);
    draw();
  }
  function schedule(delay){
    clearTimeout(timer);
    if(!unbound&&(joinedHere()||onBoard()))timer=setTimeout(poll,delay??(joinedHere()?5000:12000));
  }
  async function poll(){
    if(!signedIn()||(!onBoard()&&!joinedHere()))return;
    if(polling||opening||navigating){pulseAgain=true;return}
    const id=epoch, active=joinedHere();
    polling=true;pulseAgain=false;
    try{
      lastBusy=busy();
      const result=active?await post({...guard('heartbeat'),busy:lastBusy,client_id:pageClientId}):await api(endpoint);
      if(id===epoch){warned='';accept(result)}
    }catch(error){
      if(id!==epoch)return;
      unbound=error.status===403;
      warned=unbound?'会议模式需要绑定委员会账号。个人语音录入仍可在项目详情中使用。':error.message;
      if(unbound&&active){detach();return}
      // A fallback read would replace the warning with another member's room.
      if(active&&!error.sessionChanged){
        try{
          const latest=await api(endpoint);
          if(id===epoch){warned='';accept(latest)}
        }catch{warned='会议同步中断，正在重试。未提交内容仍留在本页。'}
      }
      draw();
    }finally{polling=false;schedule(pulseAgain?0:undefined)}
  }
  const busyChanged=()=>{if(joinedHere()&&lastBusy!==busy())schedule(0)};
  function startOrder(){
    // This index contains the full, deduplicated agenda before personal filters.
    if(agendaFilter){
      agendaFilter='';
      renderMeetingItems();
    }
    return [...miDetailsByTopic.keys()].filter(topicURL);
  }
  async function enterMeeting(){
    if(opening||joinedHere()||!signedIn())return;
    if(!room){await poll();if(!room)return}
    if(!room.active&&room.member!==liaison&&!confirm('本周会议尚无主持人。要举手主持并带领大家逐项评审吗？'))return;
    const starting=!room.active;
    const topics=starting||room.phase==='discussion'?startOrder():[];
    const autoOpt=starting&&room.member===liaison&&auto.checked;
    opening=true;epoch++;warned='';draw();
    oldFocus=miLayout.dataset.focus;
    const float=!miDetailWindow&&room.phase!=='review'?openMiDetailWindow():null;
    try{
      const result=starting?await post({action:'start',topics,review_week:window.SparkCalendar?.selected()}):await api(endpoint);
      await float;
      ownFloat=!!float&&!!miDetailWindow;
      if(!result.active)throw new Error('会议状态已变化，请刷新后重试。');
      joined=result.session_id;automatic=autoOpt&&result.host===result.member;
      auto.checked=false;
      if(result.phase==='discussion'){
        setMiFocus(miDetailWindow?'all':'detail');
        if(!miDetailWindow)warned='可在工作台内评审，或点击「项目浮窗」重试。';
      }
      room=null;accept(result);
      if(automatic)prepare(result,'');
    }catch(error){
      await float;
      if(float&&miDetailWindow)closeMiDetailWindow();
      warned=error.message;
      try{room=await api(endpoint)}catch{}
    }finally{opening=false;draw();schedule(800)}
  }
  function prepare(s,id){
    Promise.resolve(window.SparkMinutes?.open({...s,finishedTopic:id},'prepare'))
      .catch(error=>{warned=error.message;draw()});
  }
  async function change(action,extra={},s=room){
    if(navigating||!joinedHere()||s.session_id!==joined)return;
    navigating=true;epoch++;warned='';draw();
    try{
      const result=await post({...guard(action,s),...extra});
      accept(result);
      if(action==='next'&&automatic&&!extra.defer&&extra.decision!=='暂无沟通'&&isHost())prepare(result,s.current.topic_id);
      return true;
    }catch(error){
      warned=error.message;draw();return false;
    }finally{navigating=false;draw();schedule(600)}
  }
  function modal(doc,heading){
    const dialog=doc.createElement('dialog');dialog.className='comment-dialog live-dialog';
    dialog.setAttribute('aria-label',heading);
    dialog.innerHTML='<h3>'+esc(heading)+'</h3>';
    dialog.addEventListener('close',()=>{if(decisionDialog===dialog)decisionDialog=null;dialog.remove()});
    doc.body.append(dialog);return dialog;
  }
  function offerSummary(box,s,form){
    const fields=form.elements, ui=form.querySelector('.live-summary');
    if(!s.opinions?.some(o=>o.note?.trim())){
      ui.textContent='尚无委员提交具体意见，可直接填写纪要说明。';
      return;
    }
    ui.innerHTML='<button type="button" class="live-suggest">AI 整理意见</button>'+
      '<div class="live-consent" hidden>将本项已提交的委员意见交给工作台配置的 AI，可能产生费用。'+
      '<button type="button">确认并整理</button></div>'+
      '<div role="status"></div><div class="live-summary-text" hidden></div>'+
      '<button type="button" class="live-use" hidden>用作纪要说明</button>';
    let beforeSuggestion='';
    const ask=ui.querySelector('.live-suggest'),consent=ui.querySelector('.live-consent');
    const submit=consent.querySelector('button'), output=ui.querySelector('.live-summary-text');
    const status=ui.querySelector('[role=status]'), use=ui.querySelector('.live-use');
    const current=()=>box.isConnected&&box.open&&isHost()&&s.token===room.token&&
      !form.querySelector('button[type=submit]').disabled;
    ask.onclick=()=>{
      if(!current())return;
      ask.hidden=true;consent.hidden=false;submit.focus();
    };
    submit.onclick=async()=>{
      if(!current()||submit.disabled)return;
      submit.disabled=true;consent.hidden=true;
      beforeSuggestion=fields.note.value;
      status.textContent='正在整理，仍可手动填写。';
      try{
        const result=await api(endpoint+'/suggest',{method:'POST',body:JSON.stringify({
          session_id:s.session_id,token:s.token
        })});
        if(!current())return;
        const proposed=String(result.text||'').trim();
        if(!proposed||proposed.length>fields.note.maxLength)throw new Error('建议内容为空或过长。');
        output.textContent=proposed;output.hidden=false;use.hidden=false;
        status.textContent='建议稿 · 请核对共识、数字与否定表述。采用后将替换纪要说明。';
      }catch(error){
        if(!current())return;
        status.textContent=error.message+' 可继续手动填写。';
        ask.hidden=false;submit.disabled=false;
      }
    };
    use.onclick=()=>{
      if(!current()||ui.hidden||!output.textContent)return;
      if(fields.note.value!==beforeSuggestion&&!confirm('手填说明已有变化，确认替换为建议文字？'))return;
      fields.note.value=output.textContent;fields.note.dispatchEvent(new Event('input',{bubbles:true}));
      use.hidden=true;status.textContent='已填入纪要说明，请核对后再提交。';
      fields.note.focus();
    };
  }
  function confirmCard(doc,s){
    if(decisionDialog?.open)return;
    const phase=s.current.bucket, progress=phase==='in_progress', majority=s.majority??s.current.majority;
    const info=s.current.execution;
    const review=progress && info?.scene && !info.legacy && !['通过','拒绝','待定'].includes(majority) ? info : null;
    const choices=s.stale?[]:window.MinutesTable.confirmOptions(phase,majority,review,!!s.current.timeout_hint);
    const waiting=s.missing||[], writing=s.busy||[], danger=waiting.length||writing.length;
    const box=modal(doc,'确认评审完毕');
    decisionDialog=box;box.dataset.token=s.token;
    const notes=(s.opinions||[]).map(o=>'<p><b>'+esc(memberName(o.username))+' · '+esc(voteLabel(o))+'</b> '+esc(o.note)+'</p>').join('');
    const warning=[waiting.length?'尚未提交表决的委员有 '+names(waiting)+'。':'',
      writing.length?names(writing)+' 仍在输入或等待转写。':'',s.warning,
      s.budget_conflict?'委员建议的拨款金额不一致，请核对后填写。':'',
      s.stale?'本轮已有变化，只能暂缓。':!majority?
        (choices.length?'尚未形成多数意见。':'尚未形成多数意见，只能暂缓。'):''].filter(Boolean).join(' ');
    box.insertAdjacentHTML('beforeend','<form><strong>#'+esc(s.current.topic_id)+' '+esc(s.current.title)+'</strong>'+
      (notes?'<div class="live-opinions">'+notes+'</div>':'')+
      '<div class="live-warning">'+esc(warning)+'</div>'+
      '<label>决议<select name="decision" required>'+
      (progress&&choices.length?'<option value="">请选择本次处理方式</option>':'')+
      choices.map(v=>'<option value="'+esc(v)+'">'+esc(v==='待定论'?'待定论 · 需回复':v)+'</option>').join('')+
      '<option value="defer">暂缓本项，不起草</option></select></label>'+
      '<label class="live-opt"><input type="checkbox" class="check" name="payout">同时同意拨款</label>'+
      '<div class="comment-hint" aria-live="polite"></div>'+
      '<label>'+(progress?'拨款比例或金额（美元）':'确认立项金额（美元）')+
      '<input name="budget" autocomplete="off" inputmode="'+(progress?'text':'decimal')+
      '" placeholder="'+(progress?'例如 40% 或 400 USD':'请按会议最终结论填写')+'"></label>'+
      '<div class="live-summary"></div>'+
      '<label>纪要说明<textarea name="note" rows="3" maxlength="4000" placeholder="仅填写已达成共识的内容"></textarea></label>'+
      (danger?'<label class="live-opt"><input type="checkbox" class="check" name="force" required>已核对未完成项，仍要继续</label>':'')+
      '<p role="alert"></p><div class="actions"><button type="button" class="live-cancel">返回讨论</button><button class="primary" type="submit">写入纪要并继续</button></div></form>');
    const form=box.querySelector('form'), fields=form.elements;
    if(choices.includes('拒绝')){
      const label=doc.createElement('label'), option=doc.createElement('select');
      option.name='resubmission';
      for(const [value,caption] of Object.entries(window.MinutesTable.resubmissionLabels)){
        option.add(new Option(caption,value));
      }
      label.append('重提许可',option);
      fields.decision.parentElement.after(label);
    }
    fields.note.value=s.current.suggested_note||'';
    if(!progress&&!majority)fields.decision.value='defer';
    if(choices.length&&majority)offerSummary(box,s,form);
    const submit=form.querySelector('button[type=submit]'), err=form.querySelector('[role=alert]');
    const readReview=review&&window.MinutesTable.executionFields({row:{execution:review,topic_id:s.current.topic_id},
      decision:fields.decision,budget:fields.budget,note:fields.note,choices,initial:'',confirming:true,live:true});
    function update(){
      const value=fields.decision.value, defer=value==='defer', interim=value==='待定论';
      if(fields.resubmission){
        fields.resubmission.parentElement.hidden=value!=='拒绝';
        if(value!=='拒绝')fields.resubmission.value='unspecified';
      }
      if(readReview){
        fields.payout.parentElement.hidden=true;
        form.querySelector('.live-summary').hidden=fields.note.parentElement.hidden||value==='暂无沟通';
        err.textContent='';
        text(submit,defer?'暂缓并继续':'写入纪要并继续');
        return;
      }
      fields.payout.parentElement.hidden=value!=='通过评审';
      if(value!=='通过评审')fields.payout.checked=false;
      const payout=value==='同意拨款'||fields.payout.checked;
      const funding=payout||['通过','有条件通过'].includes(value);
      fields.budget.parentElement.hidden=!funding;fields.budget.required=funding;
      if(!funding||progress)fields.budget.value='';
      text(form.querySelector('.comment-hint'),interim?'告知申请人评审仍在进行，不作结论或拨款承诺。':
        value==='因超时关停'?s.current.timeout_hint+' 仅关闭本次申请。':
        value==='暂无沟通'?'仅记录纪要，不生成回复。':payout?'只记录拨款决议，不会执行付款。':
        value==='通过评审'?'仅通过本次评审。如需一并拨款，请勾选并填写比例或金额。':'');
      fields.note.parentElement.hidden=!value||defer||interim||value==='因超时关停';
      form.querySelector('.live-summary').hidden=fields.note.parentElement.hidden||value==='暂无沟通';
      fields.note.required=value==='未通过评审';
      fields.note.placeholder=fields.note.required?'请填写可向申请人说明的未通过原因（必填）':'仅填写已达成共识的内容';
      err.textContent='';
      text(submit,defer?'暂缓并继续':'写入纪要并继续');
    }
    fields.decision.onchange=fields.payout.onchange=update;update();
    fields.budget.onkeydown=e=>{if(e.key==='Enter')e.preventDefault()};
    form.querySelector('.live-cancel').onclick=()=>box.close();
    form.onsubmit=async e=>{
      e.preventDefault();
      if(navigating||submit.disabled)return;
      if(room?.token!==s.token||!isHost()){err.textContent='评审信息已变化，请重新核对。';return}
      const decision=fields.payout.checked?'通过评审 + 同意拨款':fields.decision.value,defer=decision==='defer';
      const details=readReview&&!defer?readReview(err):{};
      if(!details)return;
      if(decision==='拒绝'&&fields.resubmission)details.resubmission=fields.resubmission.value;
      const budget=fields.budget.required?fields.budget.value.trim():'';
      if(fields.budget.required&&!(progress?window.MinutesTable.validFunding(budget):
          /^\d{1,9}(?:\.\d{1,2})?$/.test(budget)&&Number(budget)>0)){
        err.textContent=progress?'请填写正数美元金额或不超过 100% 的正比例，最多两位小数。':
          '请填写大于零的美元金额，整数最多九位，最多两位小数。';
        fields.budget.focus();return;
      }
      const note=fields.note.parentElement.hidden?'':fields.note.value.trim();
      if(fields.note.required&&!note){err.textContent='请在纪要说明中填写未通过原因。';fields.note.focus();return}
      submit.disabled=true;
      const ok=await change('next',{decision:defer?'':decision,budget,note:defer?'':note,...details,
        token:s.token,defer,force:fields.force?.checked===true},s);
      if(ok){box.close();return}
      err.textContent=warned;submit.disabled=false;
    };
    box.showModal();
  }
  function chooseScene(doc,s) {
    if(sceneDialog?.open||!s.current?.execution||s.current.bucket!=='in_progress')return;
    const box=modal(doc,'切换评审事项');
    sceneDialog=box;box.dataset.token=s.token;
    const info=s.current.execution;
    const choices=Object.entries(window.MinutesTable.sceneNames)
      .map(([key,name])=>'<option value="'+key+'">'+esc(name)+'</option>').join('');
    box.insertAdjacentHTML('beforeend','<form><strong>'+esc(s.current.title)+'</strong>'+
      '<p class="muted">'+esc(info.reason||'请按本次讨论内容选择评审事项。')+'</p>'+
      '<label>本次评审事项<select name="review_scene">'+choices+'</select></label>'+
      '<p>切换后所有参会人将同步更新表决选项。原有表态保留在历史中，请委员重新表决。</p>'+
      '<p role="alert"></p><div class="actions"><button type="button">取消</button>'+
      '<button type="submit" class="primary">确认切换</button></div></form>');
    const form=box.querySelector('form'), select=form.elements.review_scene;
    const error=form.querySelector('[role=alert]'), submit=form.querySelector('button[type=submit]');
    select.value=info.scene;
    select.onchange=()=>{submit.disabled=select.value===info.scene&&!info.legacy};
    select.onchange();
    form.querySelector('button[type=button]').dataset.discardEdit='';
    form.querySelector('button[type=button]').onclick=()=>box.close();
    form.onsubmit=async e=>{
      e.preventDefault();
      if(submit.disabled||navigating||!isHost()||room.token!==s.token)return;
      if(busy()||room.busy?.length){error.textContent='仍有人在输入，请先提交意见或等待转写完成。';return}
      submit.disabled=true;
      const ok=await change('scene',{token:s.token,review_scene:select.value},s);
      if(ok){box.close();return}
      error.textContent=warned;
      select.onchange();
    };
    box.showModal();
  }
  async function showQueue(drafts,week,target){
    reviewQueues={pending:[],reviewed:[],published:[]};
    for(const draft of drafts)reviewQueues[draft.viewer_status]?.push(draft);
    scope=reviewing();reviewWeek=week;reviewCategory='';reviewQueueMode=target?.viewer_status||'pending';
    applyReviewWeekFilter();updateReviewBadge(reviewQueues.pending.length);
    const index=target?reviewList.findIndex(d=>d.id===target.id):0;
    if(index<0||!switchView('review'))return;
    setReviewMode('draft');
    await selectReviewQueue(reviewQueueMode,index);
  }
  async function openReview(sync=false,initialDrafts=null){
    if(!reviewing()||draftFollowing)return;
    if(!canFollowReview()){followPause=true;warned='请先保存修改并完成当前批注。';draw();return}
    draftFollowing=true;
    const id=(!isHost()||initialDrafts)?room.draft_id:0, session=joined, turn=viewRevision;
    try{
      const drafts=initialDrafts||(await api('/api/drafts')).drafts||[];
      if(!reviewing()||session!==joined||(sync&&room.draft_id!==id))return;
      if(turn!==viewRevision){followPause=true;return}
      if(!canFollowReview()){followPause=true;return}
      const rows=drafts.filter(d=>(d.reply_week||reviewWeekKey(d.created_at))===room.week&&
        room.review_topics?.includes(String(d.topic_id))&&['pending','reviewed'].includes(d.viewer_status));
      const selected=id&&rows.find(d=>d.id===id);
      const target=selected||((!id||initialDrafts)&&(rows.find(d=>d.viewer_status==='pending')||rows[0]));
      if(!target){warned='本次会议暂未找到可审阅的草稿，起草完成后请重试。';followPause=!!id;return}
      followPause=false;draftShared=id||target.id;
      warned=id&&!selected?'主持人选中的草稿已不可用，已打开本次会议的其他草稿。':'';
      await showQueue(drafts,room.week,target);
      if(!sync)window.focus();
    }catch(error){warned=error.message;followPause=true}
    finally{draftFollowing=false;draw()}
  }
  async function draftChanged(draft){
    if(opening||!reviewing()||!isHost()||!draft?.id||draft.id===room.draft_id||
       !room.review_topics?.includes(String(draft.topic_id))||draft.viewer_status==='published'||
       (draft.reply_week||reviewWeekKey(draft.created_at))!==room.week)return;
    await change('draft',{draft_id:draft.id});
  }
  async function operate(action,doc){
    if(navigating||!joinedHere())return;
    if(action==='scene'&&discussing()&&isHost())return chooseScene(doc,room);
    if(action==='talk'){openTalk(room.current?.topic_id);return}
    if(action==='float'){
      if(!miDetailWindow){await openMiDetailWindow();ownFloat=!!miDetailWindow}
      if(miDetailWindow)setMiFocus('all');
      draw();return;
    }
    if(action==='leave'){
      epoch++;
      if(lastBusy)post({...guard('heartbeat'),client_id:pageClientId,busy:false}).catch(()=>{});
      detach();schedule(0);return;
    }
    if(action==='skip'&&canSkip()){
      if(busy()){warned='请先提交本人意见，或等待语音转写完成。';draw();return}
      const before=room, force=!!before.busy?.length;
      if(force&&!doc.defaultView.confirm(names(before.busy)+' 仍在输入或等待转写。确定跳过 #'+
        before.current.topic_id+' 吗？此次跳过不会写入决议或纪要。'))return;
      return change('skip',{token:before.token,force},before);
    }
    if(action==='next'&&isHost()&&discussing()){
      if(busy()){warned='请先提交本人意见，或等待语音转写完成。';draw();return}
      const before=room;
      try{
        const latest=await api(endpoint);
        if(room.session_id!==before.session_id||room.revision!==before.revision||!isHost())return;
        accept(latest);
        if(isHost()&&discussing()&&latest.revision===before.revision)confirmCard(doc,latest);
      }catch(error){warned=error.message;draw()}
      return;
    }
    if(action==='takeover'&&room.can_takeover&&confirm('主持人已离线。确定接替主持吗？'))await change('takeover');
    if(action==='end'&&isHost()){
      const pending=room.busy?.length?names(room.busy)+' 仍在输入。':'';
      const question=discussing()?'仍有项目待讨论。提前结束会议并保留已确认的纪要吗？':'确定结束本次会议？未完成的草稿仍可在审阅队列处理。';
      const open=room.queue.length-room.index+room.completed.filter(r=>r.defer||r.skipped).length;
      if(confirm(pending+question+'\n本期保留 '+open+' 项未决或跳过的事项，未发布草稿仍可继续处理。')){
        await change('end',{force:!!discussing()||!!pending});window.SparkCalendar?.refresh();
      }
    }
    if(action==='queue'){
      const d=modal(doc,'本次会议议程');
      const list=doc.createElement('ol');list.className='live-schedule';
      for(const [i,item] of room.queue.entries()){
        const p=doc.createElement('li'),done=room.completed[i];
        const status=done?(done.skipped?'已跳过':done.defer?'已暂缓':done.decision):i===room.index?'讨论中':'待讨论';
        if(i===room.index)p.setAttribute('aria-current','step');
        p.textContent=status+' · '+MEETING_BUCKET_LABELS[item.bucket]+' · #'+item.topic_id+' '+item.title;
        list.append(p);
      }
      d.append(list);
      if(room.skipped.length){
        const label=doc.createElement('h4');label.textContent='开会前已跳过';d.append(label);
        for(const item of room.skipped){
          const p=doc.createElement('p');p.textContent='#'+item.topic_id+' '+item.title+' · '+item.reason;d.append(p);
        }
      }
      const done=doc.createElement('button');done.textContent='关闭';done.onclick=()=>d.close();d.append(done);d.showModal();
    }
    if(action==='review')await openReview();
    if(['minutes','drafts'].includes(action)){
      try{await window.SparkMinutes.open(room,action);window.focus()}
      catch(error){warned=error.message;draw()}
    }
  }
  function place(){
    const target=$('.view.active');
    if(!target)return;
    if(onBoard()){toolbar.after(strip);unbound=false;if(!joinedHere())schedule(0)}
    else if(joinedHere())target.prepend(strip);
  }
  // A handoff opens an authorised queue only. It cannot start a meeting, elect
  // a host, select a shared draft on the host's behalf, or turn on automatic drafting.
  const safeHandoff=()=>!window.SparkEdits?.hasUnsaved()&&
    document.documentElement.dataset.sparkUnsaved!=='1'&&canFollowReview();
  async function panelHandoff(link=panelReviewLink){
    if(!signedIn()){toast('请使用已绑定委员会身份的账号审阅草稿。',true);return}
    if(opening||joinedHere()||!safeHandoff())return;
    const session=state.session, view=$('.view.active'), ticket=reviewTicket, turn=viewRevision;
    const current=()=>state?.session===session&&signedIn()&&ticket===reviewTicket&&
      turn===viewRevision&&view===$('.view.active')&&safeHandoff();
    opening=true;epoch++;
    try{
      if(link==='#meeting-review'){
        const start=await api(endpoint);
        if(!start.active||start.phase!=='review'||!start.session_id){
          toast(start.active?'会议尚在讨论中，请在决议结束后进入审阅。':'当前没有正在审阅的会议。');return;
        }
        const {drafts=[]}=await api('/api/drafts');
        // The chair can end or replace a meeting while the draft list loads.
        const latest=await api(endpoint);
        if(!current())return;
        if(!latest.active||latest.phase!=='review'||latest.session_id!==start.session_id||
           latest.member!==start.member||latest.week!==start.week){
          toast('会议已结束或发生变化，请从评审侧栏重新进入。');return;
        }
        joined=latest.session_id;
        accept(latest,false);place();
        await openReview(false,drafts);
      }else{
        const queue=await api('/api/drafts?work=1'),{drafts=[]}=queue;
        if(!current())return;
        globalThis.SparkPublication?.render(queue);
        const pending=drafts.filter(d=>d.viewer_status==='pending');
        const id=link==='#review'?0:Number(link.slice('#review-draft-'.length));
        const weekOf=d=>d.reply_week||reviewWeekKey(d.created_at);
        const week=reviewWeekKey(new Date().toISOString());
        const target=id?pending.find(d=>d.id===id):pending.find(d=>weekOf(d)===week)||pending[0];
        if(id&&!target){toast('这份草稿已不在你的待审队列中，请刷新评审侧栏。');return}
        await showQueue(drafts,target?weekOf(target):week,target);
      }
    }catch(error){toast('无法进入草稿审阅。'+error.message,true)}
    finally{opening=false;draw();schedule()}
  }
  const views=new MutationObserver(place);
  for(const view of $$('.view'))views.observe(view,{attributes:true,attributeFilter:['class']});
  window.addEventListener('spark-draft-progress',e=>{
    if(isHost()&&automatic&&e.detail?.sessionId===joined)text(progress,e.detail.message||'');
  });
  window.addEventListener('pagehide',()=>{clearTimeout(timer);epoch++});
  window.addEventListener('pageshow',()=>schedule(0));
  enter.onclick=()=>{globalThis.SparkReader?.close(false);enterMeeting()};
  function opinionGuard(topic,week,number,own){
    if(!discussing())return {};
    if(room.week!==week||String(room.current.topic_id)!==topic||room.current.number!==number)
      throw new Error('会议项目或轮次已切换，请刷新后再提交。');
    const snapshot=own?Object.fromEntries(['decision','note','origin_week','updated_at'].map(k=>[k,own[k]||''])):null;
    if(own?.review_scene)Object.assign(snapshot,{review_scene:own.review_scene,budget:own.budget||''});
    if(own?.budget_basis)snapshot.budget_basis=own.budget_basis;
    return {meeting:{session_id:room.session_id,revision:room.revision,expected_own:snapshot}};
  }
  window.SparkMeeting={joinedHere,locked,busyChanged,draftChanged,includesDraft,opinionGuard};
  place();
  // Only request an existing pending draft. The page retains control of its current editors.
  window.addEventListener('message',event=>{
    const m=event.data;
    if(event.source!==window||event.origin!==location.origin||m?.source!=='spark-talk-extension'||
       m.type!=='open-pending-draft'||typeof m.requestId!=='string'||m.requestId.length>64||
       !Number.isSafeInteger(m.draftId)||!(/^[1-9]\d{0,14}$/).test(m.draftId))return;
    const accepted=Boolean(signedIn()&&!opening&&!joinedHere()&&!pendingAIRequest&&safeHandoff());
    window.postMessage({source:'spark-workbench',type:'draft-handoff',requestId:m.requestId,accepted},location.origin);
    if(accepted)panelHandoff('#review-draft-'+m.draftId);
  });
  if(panelReviewLink){
    if(state?.session)panelHandoff();
    else window.addEventListener('spark-review-ready',()=>panelHandoff(),{once:true});
  }
})();
