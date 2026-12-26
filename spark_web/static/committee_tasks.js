// Read-only projection shared with the side panel. No vote or draft write on navigation.
(() => {
  'use strict';
  const box = document.getElementById('committeeTasks');
  if (!box) return;
  const member = () => (state?.session?.forum_username || '').trim().replace(/^@/,'').toLowerCase();
  const active = () => !isGuest() && state?.session?.committee_member &&
    $('#view-overview').classList.contains('active');
  const groups = {vote:'待我表决',review:'待我核稿',waiting:'等待他人',followup:'联络员跟进',reviewed:'本周已阅'};
  const liaison = 'xingtianchunyan';
  let generation = 0, navigation = 0, selected = '', owner = '';
  function node(parent, tag, value, cls='') {
    const n=document.createElement(tag);
    if (cls) n.className=cls;
    n.textContent=value; parent.append(n); return n;
  }
  function button(parent, value, handler, cls='') {
    const b=node(parent,'button',value,cls); b.type='button'; b.onclick=handler; return b;
  }
  function safe() {
    return !window.SparkMeeting?.joinedHere?.() && !window.SparkMeeting?.locked?.() &&
      !window.SparkEdits?.hasUnsaved() && !document.querySelector('dialog[open]') &&
      !reviewBusy && !reviewDirty() && document.documentElement.dataset.sparkUnsaved!=='1';
  }
  async function open(row, key) {
    if (!safe()) return toast('请先保留未保存的内容、完成弹窗操作或退出会议跟随。',true);
    const turn=++navigation, session=state.session;
    const current=()=>turn===navigation && session===state?.session && active() && safe();
    const topic=String(row.topic_id||'');
    try {
      if (row.kind==='review') {
        if (!Number.isSafeInteger(row.draft_id) || row.draft_id<1) throw Error('草稿标识无效，请更新待办。');
        if (!await refreshReviewQueues({opening:true}) || !current()) return;
        const mode=['pending','reviewed'].find(k=>reviewQueues[k].some(
          d=>d.id===row.draft_id && String(d.topic_id||'')===topic));
        if (!mode || (key==='review' && mode!=='pending')) throw Error('该稿已移出原队列，请更新待办。');
        reviewWeek='*'; reviewCategory='';
        if (!switchView('review')) return;
        setReviewMode('draft');
        await selectReviewQueue(mode,0,row.draft_id);
      } else {
        const records=await api('/api/business-records');
        if (!current()) return;
        const card=Object.values(records.agenda?.items||{}).flat().find(
          c=>String(c.post_id)===topic && (c.review_week||records.agenda.week)===row.week);
        if (!card) throw Error('项目已移出本轮，请更新待办。');
        state.records=records.records; state.agenda=records.agenda;
        if (!switchView('meeting-items')) return;
        const detail=miDetailsByTopic.get(topic);
        if (!detail) throw Error('当前项目不可用，请核对上会项目。');
        if (!miDetailWindow) setMiFocus('detail');
        showMiDetail(detail.item,detail.label,detail.weekly);
        if (!miDetailWindow) miDetailSlot.scrollIntoView({block:'nearest'});
      }
    } catch(e) { if (turn===navigation) toast(e.message,true); }
  }
  function display(data) {
    const tasks=data.tasks, host=owner===liaison;
    const keys=Object.keys(groups).filter(k=>(k!=='followup'||host)&&(k!=='reviewed'||tasks[k]?.length));
    const count=k=>tasks[k]?.length||0;
    if (!keys.includes(selected)) selected=keys.find(count)||keys[0];
    const tabs=node(box,'div','','ct-tabs'), list=node(box,'div','','ct-list');
    tabs.setAttribute('role','group'); tabs.setAttribute('aria-label','按操作查看');
    const rows=node(list,'div','');
    function draw(key) {
      navigation++; selected=key;
      [...tabs.children].forEach((b,i)=>b.setAttribute('aria-pressed',String(keys[i]===key)));
      rows.replaceChildren(); list.scrollTop=0;
      if (!count(key)) node(rows,'p','暂无「'+groups[key]+'」事项。','muted');
      for (const r of tasks[key]||[]) {
        const row=button(rows,'',()=>open(r,key),'ct-line');
        const info=node(row,'span','','ct-info');
        const id=r.topic_id?'#'+r.topic_id:'';
        node(info,'strong',[id,r.title===id?'':r.title,r.kind==='review'&&r.number?'· 回复 '+r.number:''].filter(Boolean).join(' '));
        const hint=[r.next];
        if (host && r.missing?.length) hint.push((r.kind==='review'?'未审 ':'缺票 ')+r.missing.join('、'));
        if (host && r.automatic?.length) hint.push('超期自动已阅 '+r.automatic.join('、'));
        node(info,'span',hint.filter(Boolean).join(' · '),'muted');
        node(row,'span',r.status||'待核对','ct-state');
        node(row,'span',r.kind==='review'?'看稿 ›':'详情 ›','ct-action');
      }
    }
    for(const key of keys) {
      const tab=button(tabs,groups[key],()=>draw(key));
      node(tab,'span',String(count(key)));
    }
    draw(selected);
  }
  async function refresh() {
    const ticket=++generation, identity=member(), session=state?.session;
    navigation++;
    if (identity!==owner) selected='';
    owner=identity;
    box.replaceChildren(); box.hidden=!active();
    if (box.hidden) return;
    const head=node(box,'div','','panel-head');
    node(head,'h2',owner===liaison?'联络员总览':'我的评审');
    const update=button(head,'更新待办',()=>{selected='';refresh()});
    update.disabled=true;
    const hint=node(box,'p','正在读取待办…','muted'); hint.setAttribute('role','status');
    try {
      const data=await api('/api/committee-tasks');
      if (ticket!==generation || !active() || state.session!==session) return;
      if (data.member!==identity || !data.tasks) throw Error('身份已变化，请刷新工作台后重试。');
      hint.remove();
      display(data);
    } catch(e) {
      if (ticket===generation) hint.textContent='待办暂不可用 · '+e.message;
    } finally { update.disabled=false; }
  }
  async function focus(pane,topic,week) {
    if (!state?.session?.committee_member || isGuest() || !/^[1-9]\d{0,14}$/.test(topic)) return;
    const slot=node(pane,'section','正在核对本轮材料…','ct-focus');
    const session=state.session, identity=member();
    const current=()=>slot.parentNode===pane && pane.dataset.topic===topic && state?.session===session;
    try {
      const data=await api('/api/committee-tasks/detail?topic_id='+topic);
      if (!current()) return;
      const f=data.focus;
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
          if (Number.isSafeInteger(row.floor) && row.floor>0)
            dd.append(' ',miFloorLink(topic,row.floor,'#'+row.floor));
        }
      }
      facts(slot,f.items);
      if (f.funds?.length) {
        const ledger=node(slot,'details','');
        node(ledger,'summary','资金与付款凭证');
        ledger.open=f.scene==='验收';
        facts(ledger,f.funds);
      }
    } catch(e) { if (current()) slot.textContent='材料暂不可用 · '+e.message; }
  }
  window.CommitteeTasks={refresh,focus,leave(){navigation++;generation++}};
})();
