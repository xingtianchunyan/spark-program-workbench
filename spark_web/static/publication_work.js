// All publication actions are reminders, copy checks or links to already public posts.
(() => {
  const box=$('#publicationWork'),list=$('#publicationList'),calendar=$('#publishedWeek');
  const form=$('#publicationPlan'),date=$('#publishOn'),clear=$('#clearPublishOn');
  const stages=['已决议待起草','依据变化待复核','待改或复审','待我审阅','待委员审阅','已审待发','待核对发布关联','审阅到期未表态'];
  let choices=[];
  function node(tag, text, className=''){
    const el=document.createElement(tag);
    el.textContent=text;el.className=className;return el;
  }
  function timestamp(iso){
    const dt=new Date(iso);
    return Number.isNaN(dt.getTime())?'待核对':dt.toLocaleString('zh-CN',{
      timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false
    });
  }
  function label(row){
    return [reviewWeekLabel(row.week),row.round&&'第 '+row.round+' 轮',row.decision].filter(Boolean).join(' · ');
  }
  function period(d){return d.reply_week||reviewWeekKey(d.created_at)}
  function summary(doc){
    const due=doc.publish_on?[doc.publish_due,doc.publish_on].filter(Boolean).join(' '):'';
    const checked='明示同意 '+(doc.approvals?.length||0)+' 人';
    return [due,doc.my_review?.automatic?'我的审阅已到期':'',checked,...(doc.publication_alerts||[])].filter(Boolean).join(' · ');
  }
  async function visit(item){
    if(reviewBusy||!mayLeaveReview())return;
    try{
      if(!item.id){
        await SparkMinutes.open({week:item.week,meeting_id:item.meeting_id},'drafts');
        return;
      }
      reviewWeek=period(item)||'*';reviewCategory='';reviewQueueMode=item.viewer_status;
      applyReviewWeekFilter();
      const index=reviewList.findIndex(d=>d.id===item.id);
      if(index<0)return toast('该草稿已离开当前列表，请刷新后核对。',true);
      box.open=false;
      await selectReviewQueue(item.viewer_status,index);
    }catch(err){toast(err.message,true)}
  }
  function render(data){
    choices=data.undrafted||[];
    const open=(data.drafts||[]).filter(d=>d.viewer_status!=='published');
    const old=calendar.value;
    const postingWeeks=[...new Set((data.drafts||[]).map(d=>d.published_week).filter(Boolean))].sort().reverse();
    calendar.replaceChildren(new Option('全部实际发帖周',''),...postingWeeks.map(w=>new Option('发帖于 '+reviewWeekLabel(w),w)));
    if(postingWeeks.includes(old))calendar.value=old;
    const grouped=new Map(stages.map(key=>[key,[]]));
    grouped.get(stages[0]).push(...choices);
    open.sort((a,b)=>(a.publish_on||'~').localeCompare(b.publish_on||'~')||period(a).localeCompare(period(b)));
    for(const d of open)(grouped.get(d.publish_stage)||grouped.get('待我审阅')).push(d);
    const due=open.filter(d=>d.publish_due==='逾期').length;
    const today=open.filter(d=>d.publish_due==='今日计划').length;
    const summaryNode=$('#publicationSummary');
    summaryNode.replaceChildren(node('strong','全部未办 · '+(open.length+choices.length)),
      node('span','待起草 '+choices.length+'　未发布 '+open.length,'muted'));
    if(due||today)summaryNode.append(node('span','逾期 '+due+'　今日计划 '+today,'publish-due'));
    list.replaceChildren();
    for(const [name,items] of grouped){
      if(!items.length)continue;
      const group=node('section','');
      group.append(node('strong',name+' · '+items.length));
      for(const d of items){
        const btn=node('button','');
        btn.type='button';
        const who='#'+d.topic_id+' '+replyDisplayTitle(d.title||d.project||'');
        const detail=d.id?[period(d)&&reviewWeekLabel(period(d)),'回复 #'+(d.reply_number||d.id),d.template,summary(d)].filter(Boolean).join(' · '):label(d);
        btn.append(node('span',who),node('small',detail,d.publish_due==='逾期'?'publish-due':'muted'));
        btn.onclick=()=>visit(d);group.append(btn);
      }
      list.append(group);
    }
    box.hidden=!list.childElementCount;
  }
  calendar.onchange=()=>{
    if(!mayLeaveReview()){calendar.value=calendar.dataset.current||'';return}
    calendar.dataset.current=calendar.value;
    if(calendar.value)reviewWeek='*';
    applyReviewWeekFilter();reviewIndex=0;showReviewItem();
  };
  function schedule(d){
    const strip=$('#publicationSchedule');
    strip.hidden=!d;
    if(!d)return;
    const published=!!d.published_post_id;
    form.hidden=published||!canManageRound();
    date.value=d.publish_on||'';
    clear.disabled=!d.publish_on;
    $('#publicationState').textContent=[d.reply_week&&reviewWeekLabel(d.reply_week),d.publish_stage].filter(Boolean).join(' · ');
    const info=$('#publicationDate');
    info.className=d.publish_due==='逾期'||d.publish_due==='今日计划'?'publish-due':'muted';
    info.textContent=published?['实际发帖 '+(d.published_at?timestamp(d.published_at):'待核对'),
      d.publication_linked_at&&'关联 '+timestamp(d.publication_linked_at),d.publish_on&&'原计划 '+d.publish_on,'北京时间'].filter(Boolean).join(' · '):
      [d.publish_on&&d.publish_due+' '+d.publish_on,d.my_review?.automatic&&'到期自动归档，未主动审阅',
       '明示同意 '+(d.approvals||[]).length+' 人'].filter(Boolean).join(' · ');
  }
  async function plan(day){
    if(reviewBusy||!reviewDocument||!canManageRound())return;
    if(reviewDirty())return toast('请先保存正文修改。',true);
    const d=reviewDocument;
    reviewBusy=true;reviewControls();form.inert=true;
    try{
      const result=await api('/api/drafts/plan',{method:'POST',body:JSON.stringify({
        id:d.id,revision:d.revision,previous:d.publish_on||'',publish_on:day
      })});
      if(reviewDocument===d)applyReviewDocument(result);
      await refreshReviewQueues();
      toast(day?'已保存发帖计划，仅提醒。':'已清除发帖计划。');
    }catch(err){toast(err.message,true)}
    finally{form.inert=false;reviewBusy=false;reviewControls()}
  }
  form.onsubmit=e=>{e.preventDefault();plan(date.value)};
  clear.onclick=()=>plan('');
  function fillSource(select,url,chosen){
    let topic='';
    try{topic=normalizeManualTopic(url).split('/').pop()}catch{/* User is still typing. */}
    const available=choices.filter(r=>r.topic_id===topic);
    select.replaceChildren(...available.map(r=>{
      const choice=new Option(label(r),r.key);
      choice.source={week:r.week,key:r.key,revision:r.revision};return choice;
    }),new Option('独立草稿 · 按创建周归档',''));
    if(available.length){
      select.prepend(new Option('请选择对应事项或独立草稿','?'));
      select.value=chosen===null?'':available.find(r=>r.key===chosen?.key)?.key||'?';
    }
  }
  function selectedSource(select){
    if(select.value==='?')throw Error('请确认原评审事项，或明确选择独立草稿。');
    return select.selectedOptions[0]?.source;
  }
  function addSource(row,item,index){
    if(item.draft_id)return;
    const label=node('label','关联原评审事项'),select=node('select','');
    select.dataset.index=index;
    fillSource(select,item.topic_url,item.source);
    select.onchange=()=>{item.source=select.value==='?'?undefined:selectedSource(select)||null};
    item.source=select.value==='?'?undefined:selectedSource(select)||null;
    item.sourceRequired=select.options.length>1;
    label.append(select);row.append(label);
  }
  function singleSource(){fillSource($('#manualDraftSource'),$('#manualDraftUrl').value)}
  window.SparkPublication={render,schedule,singleSource,addSource,selectedSource};
})();
