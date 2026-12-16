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
  const pane=$('#view-meetings .editor-pane');
  const onEdit=e=>{
    if(e.target.closest('.asr-panel,#asyncMinutes'))return;
    dirty=true;
  };
  pane.addEventListener('input',onEdit);
  pane.addEventListener('change',onEdit);
  $('#addResolution').addEventListener('click',()=>{dirty=true});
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
         row.budget||['通过','有条件通过'].includes(row.decision)||row.draft_situation?.request?.ids?.includes('payment')){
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
  async function open(room,action){
    if(action==='prepare')return prepare(room);
    if(action==='drafts'&&(meetingDraftBusy||$('#generateDraft').dataset.running||outstanding)){
      toast('起草任务仍在进行，请在完成后重新读取清单。');return;
    }
    const selected=room.meeting_id;
    const data=await api('/api/business-records');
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
  window.SparkMinutes={open,progress:()=>progress,editing:()=>dirty,loaded:()=>{dirty=false}};
})();
