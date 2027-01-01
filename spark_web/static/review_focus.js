/* The detail pane moves between documents. Its owner is the workbench tab,
   never the last window to receive a Talk or meeting message. */
window.SparkReviewFocus=(()=>{
  let current=null, timer=0, request=0, controller=null;
  const number=n=>/^[1-9]\d{0,14}$/.test(String(n));
  const active=entry=>!!entry&&entry===current&&entry.line.isConnected&&
    entry.topic===miDetailBody.dataset.topic&&sameSessionIdentity(entry.session,state?.session);
  function attach(topic,week){
    const line=document.createElement('p');
    line.className='muted mi-focus-summary';
    line.hidden=true;
    line.setAttribute('role','status');
    miDetailBody.prepend(line);
    current={topic,week,line,session:state?.session,subject:'',last:null};
    schedule();
  }
  function schedule(){
    ++request;
    controller?.abort();
    clearTimeout(timer);
    if(active(current))timer=setTimeout(check,90);
  }
  function select(key){
    const entry=current;
    if(!active(entry))return ()=>{};
    entry.subject=key;
    schedule();
    return ()=>{
      if(!active(entry))return;
      entry.subject='';
      schedule();
    };
  }
  function floorFor(entry){
    if(entry.subject)return entry.subject.split('/')[0];
    if(miFollowingTalk()&&miFollowTopic?.topicId===entry.topic)return miFollowTopic.floor;
    return '';
  }
  async function check(){
    const entry=current;
    if(!active(entry)||!number(entry.topic)||isGuest())return;
    const {topic,week,line,subject}=entry, floor=floorFor(entry);
    const serial=++request,session=captureReadSession();
    const still=()=>serial===request&&active(entry)&&session()&&floorFor(entry)===floor;
    const params=new URLSearchParams({topic_id:topic,week});
    if(floor)params.set('floor',floor);
    if(subject)params.set('subject',subject);
    controller?.abort();
    controller=new AbortController();
    const attempt=controller,stop=setTimeout(()=>attempt.abort(),10000);
    try{
      const result=await api('/api/meeting-items/focus?'+params,{signal:attempt.signal});
      if(!still())return;
      if(result.schema!=='spark.review.focus.v1'||result.topic_id!==topic||result.week!==week||
         !number(result.floor)||(floor&&String(result.floor)!==floor)||result.subject!==(subject||'primary'))
        throw Error('定位信息不匹配');
      const section=miDetailBody.querySelector('.mi-opinions'), version=section?.dataset.materialVersion;
      const editorChanged=version&&(result.material_version!==version||
        section.dataset.round!==String(result.number)||section.dataset.scene!==result.scene);
      const previous=entry.last;
      const sameTarget=previous&&previous.subject===result.subject&&previous.floor===result.floor;
      if(sameTarget&&previous.version!==result.version)entry.changed=true;
      if(!sameTarget)entry.changed=false;
      const names=(result.subjects||[]).filter(s=>s.floor===result.floor&&(!subject||s.id===subject))
        .map(s=>s.label);
      const joined=globalThis.SparkMeeting?.joinedHere?.();
      const locked=globalThis.SparkMeeting?.locked();
      const mode=locked?'跟随主持人':joined?'会议核稿':miDetailBody.dataset.fromReview==='true'?'草稿原期':
        miFollowingTalk()&&floor?'跟随 Talk':'个人浏览';
      const parts=[mode,week,'#'+result.floor,names.join('、')];
      if(result.basis_floor&&result.basis_floor!==result.floor)parts.push('采用依据 #'+result.basis_floor);
      if(editorChanged||entry.changed)parts.push('材料或事项已变，请保留输入并刷新核对');
      if(result.pause_reason)parts.push(result.pause_reason);
      if(miFollowingTalk()&&!miWindowScoped)parts.push('旧扩展不区分窗口，多窗口时请暂停跟随');
      line.classList.toggle('mi-focus-changed',Boolean(editorChanged||entry.changed));
      line.textContent=parts.filter(Boolean).join(' · ');
      line.hidden=false;
      line.dataset.version=result.version;
      line.title=result.updated_at?'最后采集 '+new Date(result.updated_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})+' 北京时间':'尚无有效采集时间';
      entry.last=result;
    }catch(error){
      if(!still())return;
      delete line.dataset.version;
      line.hidden=error.status===404&&!entry.last; // A previous server can lack this optional endpoint.
      line.textContent='未能核对当前位置，已保留原项目和输入。';
    }finally{
      clearTimeout(stop);
    }
  }
  function reviewed(section){
    if(!active(current)||!miDetailBody.contains(section))return;
    current.last=null;
    current.changed=false;
    schedule();
  }
  function reconnect(){
    if(miDetailWindow&&miFollowToggle.checked&&!globalThis.SparkMeeting?.joinedHere?.())talkFollowMessage('hello');
    schedule();
  }
  window.addEventListener('online',reconnect);
  window.addEventListener('pageshow',schedule);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)schedule()});
  setInterval(()=>{
    if(!active(current))return;
    if(miDetailWindow&&miFollowToggle.checked&&!globalThis.SparkMeeting?.joinedHere?.()&&!miFollowAvailable)
      talkFollowMessage('hello');
    if(miDetailWindow||(!document.hidden&&$('#view-meeting-items').classList.contains('active')))schedule();
  },30000);
  return {attach,schedule,select,reviewed,reconnect};
})();
