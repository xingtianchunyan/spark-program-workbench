/* global $, state, main, api, add, fold, labels, opinions, executionSummary, login, floorLink, briefRows, applicantBrief, linkedText, TalkBrief,
   PanelMeeting, PanelVoice, agendaNote, project */
// A separate read-only view. Changing what is displayed must never retarget an editor.
(() => {
  'use strict';
  let open=false, personal=false, selected='', loaded='', catalog='', owner='', session='', serial=0;
  let position=null;
  const valid = number => /^[1-9]\d{0,14}$/.test(String(number));
  const visible = () => open;
  const browsing = () => open && personal;
  const rows = () => state.user.detail_projects || state.user.projects || [];
  const item = id => rows().find(p=>String(p.topic_id)===id);
  const pane = () => $('proposalBody');

  function clear() {
    serial++;
    loaded='';
    pane().replaceChildren();
    pane().removeAttribute('aria-busy');
    pane().scrollTop=0;
  }

  function show(value) {
    if (open===value || (value && !state.user)) return;
    if (value) position={topic:state.topic,editor:state.editor,scroll:main.scrollTop};
    open=value;
    document.body.classList.toggle('viewing-proposal',open);
    $('proposalPane').hidden=!open;
    for (const [tab,current] of [[$('reviewTab'),!open],[$('proposalTab'),open]]) {
      tab.setAttribute('aria-selected',String(current));
      tab.tabIndex=current?0:-1;
    }
    if (!open) {
      clear();
      if (position && position.topic===state.topic && position.editor===state.editor)
        main.scrollTop=position.scroll;
      position=null;
    }
    sync();
  }

  // Preserve the backend's units and unknowns. Neither a cash balance nor a
  // payment is inferred from user text, and only this topic's floors can open.
  function focusCard(body, topic, focus) {
    if (!focus?.scene) return;
    const card=add(body,'section','','box proposal-focus');
    add(card,'h2','本轮重点 · '+focus.scene,'accent');
    if (focus.warning) add(card,'p',focus.warning,'warn');
    function rows(entries) {
      const list=add(card,'dl');
      for (const item of entries) {
        add(list,'dt',item.label);
        const value=add(list,'dd',item.value ?? '待核对');
        if (valid(item.floor)) floorLink(value,topic,item.floor);
      }
    }
    if (focus.items?.length) rows(focus.items);
    if (focus.funds?.length) {
      add(card,'h3','资金核对');
      rows(focus.funds);
    }
  }

  function render(p) {
    const body=pane(), topic=String(p.topic_id);
    body.replaceChildren();
    add(body,'h1',p.title || '#'+topic);
    const info=[labels[p.bucket] || p.bucket, p.author && '@'+p.author,
      p.number && '第 '+p.number+' 轮',p.archived?'归档记录':p.closed?'本轮已发布':''];
    add(body,'p',info.filter(Boolean).join(' · '),'meta');
    const card=project(topic);
    if (!p.archived && !p.closed && card && card.bucket===p.bucket && card.number===p.number)
      agendaNote(body,card);
    if (String(p.floor)!=='1') floorLink(body,topic,1,'#1 主帖');
    if (p.warning) linkedText(add(body,'p','','warn'),topic,p.warning);
    focusCard(body,topic,p.focus);
    const pre=p.pre_review;
    if (pre) {
      add(body,'h2','历史预审存档（只读）');
      add(body,'p',[pre.outcome,pre.week].filter(Boolean).join(' · '),'accent');
      if (pre.reason) add(body,'p',pre.reason);
      if (pre.analysis) add(fold(body,'查看完整预审依据'),'p',pre.analysis);
    }
    if (p.execution) executionSummary(p.execution,null,topic,body,p.bucket==='in_progress' && !p.archived);
    const weeklySummary=(p.weekly?.entries || []).map(entry=>entry.summary).filter(Boolean).join('\n');
    if (!p.execution && p.overdue_7d) add(body,'p','委员会回复超过 7 天，尚未收到发帖人回应。','meta');
    applicantBrief(body,p,p.summary!==weeklySummary?p.summary:'');
    if (p.weekly?.entries?.length) {
      const facts=[];
      for (const entry of p.weekly.entries) {
        const refs=(entry.links || []).filter(ref=>valid(ref.floor) && (ref.topic_id==null || String(ref.topic_id)===topic));
        if (!refs.length) facts.push({text:TalkBrief.brief(entry.summary)});
        refs.forEach((ref,index)=>facts.push({floor:ref.floor,text:index?'':entry.summary}));
      }
      add(body,'h2','本期周报');
      briefRows(body,topic,TalkBrief.groups(facts,topic));
    }
    const votes=Object.entries(p.votes || {}).map(([k,v])=>k+' '+v+' 票');
    add(body,'h2',p.archived?'对应周委员意见':'本轮委员意见');
    add(body,'p',[p.material_week?'原期续评 · '+p.week:p.week,...votes,p.majority && '多数 '+p.majority].filter(Boolean).join(' · '),'meta');
    if (p.opinions?.length) opinions(body,p.opinions);
    else add(body,'p','暂无委员意见','meta');
    if (p.history?.length) {
      const history=fold(body,'项目记录 · '+p.history.length+' 周');
      for (const row of p.history) {
        const record=fold(history,[row.week,row.outcome].filter(Boolean).join(' · '));
        add(record,'p',row.text || '暂无详细记录');
      }
    }
  }

  async function fetchDetail(topic, key) {
    clear();
    loaded=key;
    const id=serial, member=state.user.member, csrf=state.user.csrf_token;
    const current=()=>open && serial===id && member===state.user?.member && csrf===state.user?.csrf_token;
    if (!valid(topic)) {
      add(pane(),'p','当前没有可显示的提案，请在上方选择项目。','meta');
      return;
    }
    pane().setAttribute('aria-busy','true');
    add(pane(),'p','正在读取 #'+topic+'…','meta');
    try {
      const result=await api('review-panel/detail?'+new URLSearchParams({topic_id:topic}));
      if (!current()) return;
      if (result.member!==member) throw Object.assign(Error('身份已变化'),{signedOut:true});
      if (String(result.topic_id)!==topic) throw Error('提案编号已变化，请刷新详情。');
      render(result);
    } catch (error) {
      if (!current()) return;
      if (error.signedOut || error.status===403) { login(); return; }
      pane().replaceChildren();
      add(pane(),'p',error.status===404 ? '工作台未收录 #'+topic+' 的提案详情，请选择其他项目或检查工作台版本。' :
        '无法读取 #'+topic+'。'+error.message,'warn');
    } finally {
      if (current()) pane().removeAttribute('aria-busy');
    }
  }

  function sync() {
    const user=state.user;
    $('panelTabs').hidden=!user;
    if (!user || owner!==user.csrf_token) {
      owner=user?.csrf_token || '';
      selected=catalog=session='';
      personal=false;
      $('proposalPicker').replaceChildren();
      $('proposalEditing').textContent=$('proposalTarget').textContent='';
      clear();
      if (open) show(false);
      if (!user) return;
    }
    if (!open) return;
    const room=PanelMeeting.current();
    if ((room?.session_id || '')!==session) {
      session=room?.session_id || '';
      selected='';
      personal=false;
    }
    const meeting=room?.phase==='discussion' && !!room.current;
    const following=meeting && !personal;
    $('proposalMode').hidden=!meeting;
    $('hostProposal').setAttribute('aria-pressed',String(following));
    $('personalProposal').setAttribute('aria-pressed',String(!following));
    const picker=$('proposalPicker');
    picker.hidden=following;
    const demo=user.demo===true;
    const choices=rows().filter(p=>valid(p.topic_id));
    const list=JSON.stringify(choices.map(p=>[p.topic_id,p.title]));
    if (catalog!==list) {
      catalog=list;
      picker.replaceChildren();
      add(picker,'option',demo?'模拟 Talk · 选择项目':'跟随当前 Talk').value='';
      picker.setAttribute('aria-label',demo?'模拟 Talk 项目':'选择提案');
      for (const p of choices) add(picker,'option','#'+p.topic_id+' · '+p.title).value=String(p.topic_id);
      if (!item(selected)) selected='';
    }
    const topic=String((following ? room.current.topic_id :
      selected || (!demo && state.talk?.topicId) || state.topic || choices[0]?.topic_id) || '');
    picker.value=demo && !selected ? topic : selected;
    const tracking=!selected && !demo && state.talk?.topicId===topic;
    const mode=following?'跟随主持人':meeting?'个人浏览':demo?'模拟 Talk':tracking?'当前 Talk':'个人浏览';
    $('proposalTarget').textContent=[mode,topic && '#'+topic,
      tracking && state.talk.floor && '第 '+state.talk.floor+' 楼','只读'].filter(Boolean).join(' · ');
    const target=meeting?String(room.current.topic_id):state.topic;
    const editing=$('proposalEditing');
    const recording=PanelVoice.listening() || PanelVoice.busy();
    const mismatch=target && target!==topic;
    editing.hidden=!target || !(mismatch || recording || state.dirty);
    editing.textContent=editing.hidden?'':[
      (meeting?'会议评审':'当前评审')+'仍为 #'+target,
      recording && '语音将写入该项目',state.dirty && '有未提交内容'
    ].filter(Boolean).join(' · ');
    const key=JSON.stringify([topic,session,following,following && room.current.number,following && room.current.execution?.scene]);
    if (key!==loaded) fetchDetail(topic,key);
  }

  function setup() {
    $('reviewTab').onclick=()=>show(false);
    $('proposalTab').onclick=()=>show(true);
    $('panelTabs').onkeydown=event=>{
      if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
      event.preventDefault();
      const next=event.key==='Home'?false:event.key==='End'?true:!open;
      show(next);
      $(next?'proposalTab':'reviewTab').focus();
    };
    $('proposalPicker').onchange=event=>{selected=event.target.value;sync();};
    $('hostProposal').onclick=()=>{personal=false;sync();};
    $('personalProposal').onclick=()=>{personal=true;sync();};
    $('refreshProposal').onclick=()=>{loaded='';sync();};
  }
  window.PanelProposal={setup,visible,browsing,sync};
})();
