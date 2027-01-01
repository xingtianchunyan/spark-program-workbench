// Read-only projection shared with the side panel. No vote or draft write on navigation.
(() => {
  'use strict';
  const box = document.getElementById('committeeTasks');
  if (!box) return;
  const member = () => (state?.session?.forum_username || '').trim().replace(/^@/,'').toLowerCase();
  const active = () => !isGuest() && state?.session?.committee_member &&
    $('#view-overview').classList.contains('active');
  const groups = {vote:'待我表决',review:'待我核稿',waiting:'等待他人',followup:'待我跟进',reviewed:'本周已阅'};
  // business_records still represents reminder types by their exact task label.
  const isPaymentTask=task=>task==='跟进付款并核对交易';
  // An unpatched 2.45 server ignores the opt-in. Never reinterpret another version as legacy.
  function versioned(data) {
    if (data.contract === undefined) return false;
    if (data.contract !== 'v1') throw Error('待办接口版本不兼容，请更新工作台。');
    return true;
  }
  let generation = 0, navigation = 0, selected = '', owner = '', scroll = 0;
  function node(parent, tag, value, cls='') {
    const n=document.createElement(tag);
    if (cls) n.className=cls;
    n.textContent=value; parent.append(n); return n;
  }
  function button(parent, value, handler, cls='') {
    const b=node(parent,'button',value,cls); b.type='button'; b.onclick=handler; return b;
  }
  // Demo topic numbers are fictional. Show the references without a live Talk URL.
  function addFloor(parent,topic,floor,label) {
    if (state.session.auth_method==='demo') node(parent,'span',label,'ct-reference');
    else parent.append(miFloorLink(topic,floor,label));
  }
  function safe() {
    // A stored opinion survives an in-tab jump. Keep every other editor's guard.
    const edits=window.SparkEdits;
    const blocked=edits?.hasUnsaved(true)||(document.documentElement.dataset.sparkUnsaved==='1'&&!edits?.hasUnsaved());
    return !window.SparkMeeting?.joinedHere?.() && !window.SparkMeeting?.locked?.() &&
      !window.SparkMinutes?.editing?.() && !blocked && !document.querySelector('dialog[open]') &&
      !reviewBusy && !reviewDirty();
  }
  const detailPath=topic=>'/api/committee-tasks/detail?contract=v1&topic_id='+topic;
  const moved='目标已变化，请更新待办。';
  const validId=n=>Number.isSafeInteger(n)&&n>0;
  function targetFor(row,v1){
    if (!/^[1-9]\d{0,14}$/.test(row.topic_id)) throw Error(moved);
    if (!v1) return {type:row.kind==='review'?'draft':'project'};
    const target=row.target;
    if (!target || target.topic_id!==row.topic_id) throw Error(moved);
    if (row.kind==='review') {
      if (target.type!=='draft'||target.draft_id!==row.draft_id) throw Error(moved);
    } else if (row.kind!=='vote'||!['project','minutes'].includes(target.type)||
        target.week!==row.week||target.round_number!==row.round_number||!validId(target.round_number)) {
      throw Error(moved);
    }
    return target;
  }
  function openMinutes(data,target){
    const week=data.weeks?.find(w=>w.week===target.week);
    const rows=week?.rows?.filter(r=>r.key===target.key)||[];
    const row=rows[0];
    if (!window.SparkMinutes?.render||!window.MinutesTable||!target.key||rows.length!==1||
        row.past_round||String(row.topic_id)!==target.topic_id||String(row.round)!==String(target.round_number))
      throw Error('纪要条目已变化，请更新待办。');
    // Use the exact response we validated. A second refresh can replace the selection.
    recordRequest++;
    for (const name of ['records','meetings','meeting_revisions','meetings_revision','weeks','can_confirm_week'])
      state[name]=data[name];
    if (!switchView('meetings',{snapshot:true})) return;
    SparkMinutes.render(true,week.week);
    const article=$$('#weeklyTable .wm-row').find(el=>el.dataset.key===target.key);
    const toggle=article?.querySelector('.wm-toggle');
    if (!toggle||SparkMinutes.currentWeek()?.week!==week.week) return toast(moved,true);
    const archive=article.closest('details');
    if (archive) archive.open=true;
    if (!article.classList.contains('is-open')) toggle.click();
    toggle.focus({preventScroll:true});
    article.scrollIntoView({block:'center'});
  }
  const clearPayment=()=>box.querySelector('.ct-payment')?.remove();
  function showPayment(row,detail,line){
    // The selected request can be a different matter. Recheck the whole set,
    // including payments on older floors, before displaying any of them.
    const matters=row.focus?.matters, items=detail.execution?.review_items;
    if (!Array.isArray(matters)||!Array.isArray(items)) throw Error(moved);
    const expected=matters.filter(m=>m.kind==='payment'&&m.status==='open');
    const payments=items.filter(i=>i.matters?.payment==='open');
    const floors=new Map(expected.map(m=>[m.floor,m.review_reply_floor]));
    if (!payments.length||floors.size!==expected.length||payments.length!==floors.size) throw Error(moved);
    for (const item of payments) {
      if (!validId(item.floor)||!floors.has(item.floor)||floors.get(item.floor)!==item.review_reply_floor)
        throw Error(moved);
      floors.delete(item.floor);
    }
    // A closed ballot has no editable agenda card. Stay on the overview.
    const slot=document.createElement('section');
    slot.className='ct-focus ct-payment';
    node(slot,'h3','#'+detail.topic_id+' '+row.title+' · 本轮已结束，待核对请款（只读）');
    if (detail.focus?.stale||row.focus.stale) node(slot,'p','材料可能已过期，请核对原帖。','ct-warning');
    const dl=node(slot,'dl','');
    for (const item of payments) {
      addFloor(node(dl,'dt','请款 '),detail.topic_id,item.floor,'#'+item.floor);
      const dd=node(dl,'dd',item.summary||'请核对原帖');
      const reply=item.review_reply_floor;
      if (validId(reply)) {
        dd.append(' · 验收回复 ');
        addFloor(dd,detail.topic_id,reply,'#'+reply);
      }
    }
    button(slot,'收起',()=>{
      slot.remove();
      line.querySelector('.ct-action').focus();
    });
    line.after(slot);
    slot.tabIndex=-1;
    slot.focus({preventScroll:true});
    slot.scrollIntoView({block:'nearest'});
  }
  async function open(row,key,v1,currentSession,host,line,read){
    clearPayment();
    if (!currentSession()) return toast('身份已变化，请刷新工作台。',true);
    if (!safe()) return toast('请先保留未保存的内容、完成弹窗操作或退出会议跟随。',true);
    const turn=++navigation;
    const current=()=>turn===navigation && currentSession() && active() && safe();
    const topic=String(row.topic_id||'');
    try {
      const target=targetFor(row,v1);
      const payment=v1&&row.followup_kind==='payment';
      if (payment&&(!host||key!=='followup'||target.type!=='project'||!Array.isArray(row.missing)||row.missing.length))
        throw Error(moved);
      if (target.type==='draft') {
        if (!validId(row.draft_id)) throw Error('草稿标识无效，请更新待办。');
        if (!await refreshReviewQueues({opening:true}) || !current()) return;
        const mode=['pending','reviewed'].find(k=>reviewQueues[k].some(
          d=>d.id===row.draft_id && String(d.topic_id||'')===topic &&
             (!v1||d.reply_week===row.week&&d.reply_number===row.reply_number)));
        if (!mode || (key==='review' && mode!=='pending') || (v1 && key!=='review' && mode!=='reviewed'))
          throw Error('该稿已移出原队列，请更新待办。');
        reviewWeek='*'; reviewCategory='';
        if (!switchView('review')) return;
        setReviewMode('draft');
        await selectReviewQueue(mode,0,row.draft_id,v1?row.review_round_number:null);
        return;
      }
      const [records,cardDetail]=await Promise.all([
        payment?undefined:api('/api/business-records'),
        v1&&target.type==='project'?api(detailPath(topic)):undefined
      ]);
      if (!current()) return;
      if (target.type==='minutes') return openMinutes(records,target);
      if (v1 && (!versioned(cardDetail)||cardDetail.member!==member()||cardDetail.topic_id!==topic||
          cardDetail.week!==row.week||cardDetail.round_number!==target.round_number||cardDetail.archived))
        throw Error(moved);
      if (payment) {
        if (cardDetail.is_liaison!==true||cardDetail.closed!==true||cardDetail.archived!==false) throw Error(moved);
        return showPayment(row,cardDetail,line);
      }
      if (cardDetail?.closed) throw Error(moved);
      const card=Object.values(records.agenda?.items||{}).flat().find(
        c=>String(c.post_id)===topic && (c.review_week||records.agenda.week)===row.week);
      if (!card) throw Error('项目已移出本轮，请更新待办。');
      recordRequest++;meetingItemsRequest++;forumWeeklyRequest++;
      state.records=records.records; state.agenda=records.agenda;
      if (!switchView('meeting-items',{snapshot:true})) return;
      const detail=miDetailsByTopic.get(topic);
      if (!detail) return toast('当前项目不可用，请核对上会项目。',true);
      if (!miDetailWindow) setMiFocus('detail');
      showMiDetail(detail.item,detail.label,detail.weekly,cardDetail);
      if (read&&key==='vote'&&!host&&!miDetailWindow) window.SparkReader?.openNext(topic,row.week);
      if (!miDetailWindow) miDetailSlot.scrollIntoView({block:'nearest'});
    } catch(e) { if (current()) toast(e.status===404?moved:e.message,true); }
  }
  const scenes={proposal:'新案',supplement:'补件',progress:'在研',acceptance:'验收'};
  const matters={payment:'请款',review:'验收',question:'问题',change:'变更'};
  const stages={open:'待处理',waiting:'待补件',acknowledged:'已回应待跟进'};

  function evidence(info,row) {
    const f=row.focus;
    if (!f) return;
    const evidence=node(info,'div','','ct-evidence');
    const link=(parent,floor,label)=>addFloor(parent,row.topic_id,floor,label+' #'+floor);
    if (validId(f.floor)) link(evidence,f.floor,f.floor===1?'主帖':'原文');
    if (f.excerpt) node(evidence,'span',f.excerpt,'ct-excerpt');
    if (f.stale) node(info,'span','材料可能已过期，请核对原帖','ct-warning');
    for (const m of f.matters||[]) {
      const line=node(info,'div','','ct-matter');
      const label=(matters[m.kind]||m.kind)+' · '+(stages[m.status]||m.status);
      if (validId(m.floor)&&m.floor!==f.floor) link(line,m.floor,label);
      else node(line,'span',label);
      if (validId(m.review_reply_floor)) link(line,m.review_reply_floor,'验收回复');
      if (validId(m.funding_reply_floor)) link(line,m.funding_reply_floor,'资金回复');
    }
  }

  function taskLine(list,r,key,host,v1,currentSession,week) {
    const draft=r.kind==='review', reply=v1?r.reply_number:r.number;
    const minutes=host&&r.target?.type==='minutes';
    const payment=host&&r.followup_kind==='payment';
    const row=node(list,'div','','ct-line');
    const meta=node(row,'div','','ct-meta');
    node(meta,'span',draft?'核稿':scenes[r.focus?.code]||'项目','ct-scene');
    const linked=state.session.auth_method!=='demo'&&TalkBrief.number(r.topic_id);
    const id=node(meta,linked?'a':'span','#'+r.topic_id,'ct-id');
    if (linked) {
      id.href=TALK_ORIGIN+'/t/'+r.topic_id;
      id.target='_blank'; id.rel='noopener noreferrer';
      id.setAttribute('aria-label','论坛主题 #'+r.topic_id);
      id.onclick=handleMiTalkLink;
    }
    const info=node(row,'div','','ct-info');
    const label=node(info,'div','','ct-title');
    node(label,'strong',r.title||'#'+r.topic_id);
    if (!draft) OpinionDrafts.mark(label,r.topic_id,r.week||week,r.round_number);
    if (r.week&&r.week!==week) node(label,'span','归属周 '+r.week,'ct-note');
    if (!draft&&r.round_number>1) node(label,'span','第 '+r.round_number+' 轮表决','ct-note');
    if (draft) {
      const spec=[reply?'回复 '+reply:'草稿 #'+r.draft_id,r.review_round_number&&'第 '+r.review_round_number+' 轮核稿'];
      node(label,'span',spec.filter(Boolean).join(' · '),'ct-note');
    } else {
      evidence(info,r);
    }
    if (r.material_week&&r.material_week!==r.week) node(label,'span','材料周 '+r.material_week,'ct-note');
    if (r.continuation) node(info,'span',r.continuation,'ct-note');
    const stateText=node(row,'div','','ct-state');
    const status=r.status||'待核对';
    // A reconciliation warning can take precedence over a meeting deferral in the minutes.
    const meeting=host&&r.meeting_deferred;
    node(stateText,'span',meeting?(status==='已暂缓'?'会议暂缓':status+' · 会议暂缓'):status);
    const applicant=host&&r.followup_kind==='both'?'申请人 · ':'';
    if (r.next) node(stateText,'span',applicant+r.next,'ct-note');
    if (host) {
      if (r.minutes_reason&&r.minutes_reason!==r.next) node(stateText,'span','纪要 · '+r.minutes_reason,'ct-note');
      if (r.followup_deferred) node(stateText,'span','申请人跟进暂缓','ct-note');
      if (r.missing?.length) {
        const names=r.missing.map(name=>r.comment_only?.includes(name)?name+'（仅留言）':name);
        node(stateText,'span',(draft?'未审 ':'缺票 ')+names.join('、'),'ct-note');
      }
      if (r.automatic?.length) node(stateText,'span','超期自动已阅 '+r.automatic.join('、'),'ct-note');
    }
    let action=key==='vote'?'评审':'看项目';
    if (draft) action=key==='review'?'核稿':'看稿';
    else if (minutes) action='看纪要';
    else if (payment) action='核对请款';
    const btn=node(row,'button',action,'ct-action');
    btn.type='button';
    btn.setAttribute('aria-label',[action,r.title||'#'+r.topic_id,draft&&reply&&'回复 '+reply].filter(Boolean).join('，'));
    // A floor link is a separate action. The rest of the row uses the original guarded navigation.
    row.onclick=event=>{
      const target=event?.target;
      if (target?.closest('a,.ct-id,.ct-reference')) return;
      const selection=window.getSelection();
      if (target&&!target.closest('button')&&selection&&!selection.isCollapsed&&selection.containsNode(row,true)) return;
      return open(r,key,v1,currentSession,host,row,target===btn);
    };
  }

  // These cross-week lists can overlap each other and the personal list.
  // Read their summaries independently, without changing the open review queue.
  function liaisonShortcuts(caption,currentSession,records) {
    const ticket=generation;
    const shortcuts=node(caption,'div','','ct-shortcuts');
    const publication=button(shortcuts,'起草与发布',()=>openWork(true,currentSession));
    const reminders=button(shortcuts,'联络员待办',()=>openWork(false,currentSession));
    publication.title='起草与发布 · 未发布包括审阅中、待修改和已审待发的稿件';
    reminders.title='付款提醒是联络员待办的一部分，仅供跟进核对';
    async function update(link,read) {
      link.setAttribute('aria-busy','true');
      let text;
      try { text=await read(); }
      catch { text=link.textContent+' · 数量暂不可用'; }
      if (ticket!==generation||!link.isConnected||!currentSession()||!active()) return;
      link.textContent=text;
      link.setAttribute('aria-busy','false');
    }
    return Promise.all([
      update(publication,async()=>{
        const {drafts,undrafted}=await api('/api/drafts?work=1');
        if (!Array.isArray(undrafted)||!Array.isArray(drafts)||
            drafts.some(d=>!['pending','reviewed','published'].includes(d?.viewer_status))) throw Error();
        const unpublished=drafts.filter(d=>d.viewer_status!=='published').length;
        return '待起草 '+undrafted.length+' · 未发布 '+unpublished;
      }),
      update(reminders,async()=>{
        // A full workbench read already includes fresh records. Other refreshes need their own snapshot.
        const rows=records===undefined?(await api('/api/business-records')).records:records;
        if (!Array.isArray(rows)||rows.some(r=>!Array.isArray(r?.tasks))) throw Error();
        const tasks=rows.flatMap(r=>r.tasks);
        if (tasks.some(t=>typeof t!=='string'||!t)) throw Error();
        return '联络员待办 '+tasks.length+'（付款提醒 '+tasks.filter(isPaymentTask).length+'）';
      })
    ]);
  }

  async function openWork(publication,currentSession) {
    if (!currentSession()) return toast('身份已变化，请刷新工作台。',true);
    if (!safe()) return toast('请先保留未保存的内容或退出会议跟随。',true);
    const turn=++navigation;
    const current=()=>turn===navigation&&currentSession()&&active()&&safe();
    try {
      if (publication) {
        if (!window.SparkPublication) throw Error('发布清单暂不可用，请刷新工作台。');
        if (!await refreshReviewQueues({opening:true})||!current()) return;
        const work=$('#publicationWork');
        if (work.hidden) return toast('暂无待起草或未发布的回复。');
        if (!switchView('review')) return;
        setReviewMode('draft');
        work.open=true;
        $('#publicationSummary').focus();
        await selectReviewQueue(reviewQueueMode,0);
      } else {
        const data=await api('/api/business-records');
        if (!current()) return;
        if (!Array.isArray(data.records)) throw Error('业务提醒暂不可用，请稍后重试。');
        recordRequest++;
        state.records=data.records;
        renderRecordTasks();
        const tasks=$('#recordTasks');
        if (tasks.hidden) return toast('暂无业务提醒，付款记录可在时间线核对。');
        if (!switchView('tasks',{snapshot:true})) return;
        tasks.open=true;
        tasks.querySelector('summary').focus();
      }
    } catch(e) { if (current()) toast(e.message,true); }
  }

  async function scanNotice(slot,currentSession,emptyWeek) {
    slot.setAttribute('aria-busy','true');
    try {
      const data=await api('/api/refresh/status?contract=v1');
      if (!slot.isConnected||!currentSession()||!active()) return;
      if (!versioned(data)) throw Error();
      if (data.member!==member()||!data.scan) throw Error();
      const s=data.scan;
      const warnings=[];
      if (s.running) warnings.push('扫描中，当前显示已有记录');
      if (!s.has_snapshot) warnings.push('暂无论坛快照');
      if (s.last_full_status==='partial'||s.last_full_status==='failed') {
        warnings.push(s.last_full_snapshot_updated===true?'上次完整扫描已更新快照，后续处理未完成':
          s.last_full_snapshot_updated===false?'上次完整扫描未更新快照':'上次完整扫描未完成');
      }
      // A full scan attempt can fail. Opening the agenda can also sync it independently.
      if (emptyWeek&&(!s.has_snapshot||s.last_full_status!=='ok'||s.last_full_snapshot_updated===false||
          !(Date.parse(s.last_full_at)>=Date.parse(emptyWeek+'T00:00:00+08:00'))))
        warnings.push('本周完整扫描尚未确认成功，待办可能不全。请打开「上会项目」核对');
      slot.textContent=warnings.join('。');
    } catch(e) {
      if (slot.isConnected&&currentSession()&&active()) slot.textContent=emptyWeek?
        '无法确认扫描状态，待办可能不全。请打开「上会项目」核对。':'扫描状态暂不可用，请核对论坛记录。';
    } finally {
      slot.setAttribute('aria-busy','false');
    }
  }

  function display(data,host,v1,currentSession,records) {
    const tasks=data.tasks;
    const actions=host?['followup','vote','review']:['vote','review'];
    const keys=[...actions,'waiting','reviewed'].filter(k=>{
      if (tasks[k]?.length) return true;
      if (k==='vote') return data.can_vote!==false;
      return k!=='reviewed';
    });
    const count=k=>tasks[k]?.length||0;
    const total=actions.reduce((sum,k)=>sum+count(k),0);
    const projects=new Set(actions.flatMap(k=>(tasks[k]||[]).map(r=>r.topic_id)));
    const caption=node(box,'div','','ct-caption');
    const summary=node(caption,'div','','ct-summary');
    summary.setAttribute('role','status');
    if (total) {
      for (const key of actions) {
        if (!count(key)) continue;
        const part=node(summary,'span','');
        node(part,'b',String(count(key)));
        part.append({vote:' 项表决',review:' 份核稿',followup:' 项跟进'}[key]);
      }
      node(summary,'span','涉及 '+projects.size+' 个项目','ct-note');
    } else node(summary,'span','当前清单未列出待我处理的事项');
    if (v1&&(state.refresh_status||!total)) {
      const warning=node(box,'div','','ct-warning');
      warning.setAttribute('role','status');
      scanNotice(warning,currentSession,total?'':data.week);
    }
    const tabs=node(box,'div','','ct-tabs'), list=node(box,'div','','ct-list');
    tabs.setAttribute('role','group'); tabs.setAttribute('aria-label','按操作查看');
    const combined=actions.filter(count).length>1;
    if (combined) keys.unshift('all');
    const initial=combined?'all':keys.find(count)||keys[0];
    if (selected&&(!keys.includes(selected)||(selected!=='all'&&!count(selected)))) {
      selected='';
      scroll=0;
    }
    function draw(key) {
      navigation++;
      clearPayment();
      [...tabs.children].forEach((b,i)=>b.setAttribute('aria-pressed',String(keys[i]===key)));
      list.replaceChildren(); list.scrollTop=0;
      list.classList.toggle('ct-actionable',key==='all'||actions.includes(key));
      if (key==='reviewed') node(list,'p','本周归属、本人和表决委员均已阅的未发布稿，含超期自动已阅。','ct-note');
      // Concatenate groups for convenience, never collapse votes and drafts by topic.
      for (const group of key==='all'?actions:[key]) {
        for (const r of tasks[group]||[]) taskLine(list,r,group,host,v1,currentSession,data.week);
      }
      if (key!=='all'&&!count(key)) node(list,'p','暂无「'+groups[key]+'」事项。','ct-empty');
    }
    for(const key of keys) {
      const tab=button(tabs,key==='all'?'待处理':groups[key],()=>{
        selected=key; scroll=0; draw(key);
      });
      node(tab,'span',String(key==='all'?total:count(key)));
    }
    draw(selected||initial);
    list.scrollTop=scroll;
    list.onscroll=()=>{ if (currentSession()&&active()&&list.isConnected) scroll=list.scrollTop; };
    if (host) return liaisonShortcuts(caption,currentSession,records);
  }
  async function refresh({records}={}) {
    const ticket=++generation, identity=member(), currentSession=captureReadSession();
    navigation++;
    const account=JSON.stringify([identity,state?.session?.username,state?.session?.draft_identity?.account]);
    if (account!==owner) { selected=''; scroll=0; }
    owner=account;
    box.replaceChildren(); box.hidden=!active();
    if (box.hidden) return;
    const head=node(box,'div','','panel-head ct-head');
    const title=node(head,'h2','我的评审');
    const update=button(head,'更新待办',refresh);
    update.disabled=true;
    const hint=node(box,'p','正在读取待办…','muted'); hint.setAttribute('role','status');
    try {
      const data=await api('/api/committee-tasks?contract=v1');
      if (ticket!==generation || !active() || !currentSession()) return;
      if (data.member!==identity) throw Error('身份已变化，请刷新工作台后重试。');
      const v1=versioned(data), host=v1?data.is_liaison===true:identity==='xingtianchunyan';
      // Only the legacy response can omit empty groups. Missing v1 data is not a zero count.
      const lists=Object.keys(groups).filter(k=>v1||data.tasks?.[k]!==undefined);
      if (!lists.length||lists.some(k=>!Array.isArray(data.tasks?.[k])))
        throw Error('待办数据不完整，请重新读取。');
      title.textContent=host?'联络员总览':'我的评审';
      if (data.week) node(title,'small','工作周 '+data.week+' 起');
      if (v1) globalThis.updatePendingCount?.(data.tasks.review.length);
      hint.remove();
      return display(data,host,v1,currentSession,records);
    } catch(e) {
      if (ticket===generation&&currentSession()) {
        hint.textContent='待办暂不可用 · '+e.message;
        box.replaceChildren(head,hint);
      }
    } finally { update.disabled=false; }
  }
  async function focus(pane,topic,week,taskDetail) {
    if (!state?.session?.committee_member || isGuest() || !/^[1-9]\d{0,14}$/.test(topic)) return;
    const slot=node(pane,'section','正在核对本轮材料…','ct-focus');
    const currentSession=captureReadSession(), identity=member();
    const current=()=>slot.parentNode===pane && pane.dataset.topic===topic && currentSession();
    try {
      const data=taskDetail||await api(detailPath(topic));
      if (!current()) return;
      const v1=versioned(data), f=data.focus;
      if (data.member!==identity || String(data.topic_id)!==topic || data.week!==week || !f || data.archived)
        throw Error('当前材料与所选轮次不一致，请更新上会项目。');
      slot.replaceChildren();
      node(slot,'h3',f.scene+' · 本轮依据');
      if (f.warning) node(slot,'p',f.warning,'ct-warning');
      function facts(parent, entries) {
        const dl=node(parent,'dl','');
        for (const row of entries||[]) {
          node(dl,'dt',row.label);
          const dd=node(dl,'dd',row.value||'待核对');
          if (validId(row.floor)) {
            dd.append(' ');
            addFloor(dd,topic,row.floor,'#'+row.floor);
          }
        }
      }
      facts(slot,f.items);
      if (f.funds?.length) {
        const ledger=node(slot,'details','');
        node(ledger,'summary','资金与付款凭证');
        ledger.open=v1?f.code==='acceptance':f.scene==='验收';
        facts(ledger,f.funds);
      }
    } catch(e) { if (current()) slot.textContent='材料暂不可用 · '+e.message; }
  }
  window.CommitteeTasks={refresh,focus,isPaymentTask,leave(){navigation++;generation++;clearPayment()}};
})();
