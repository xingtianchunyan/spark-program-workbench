/* global PanelHost, PanelVoice, $, state, api, ask, header, add, main, task,
   page, project, openProject, refresh, status, login, opinions, button, BASE, parseTalkLocation, syncAgreement */
// The sidebar talks to the workbench with the user's session, never through a live web tab.
(() => {
  'use strict';
  let room=null, session='', displayed='', tabId=null, epoch=0, timer=0;
  let polling=false, again=false, lastBusy=false, transition=false;
  const client='side-'+crypto.randomUUID();
  const joined=()=>Boolean(session);
  const host=()=>joined() && room?.host===room?.member;
  const canSkip=()=>host() && room.phase==='discussion' && room.can_skip===true &&
    !room.stale && room.current && room.token && displayed===cursor(room);
  const manualSkips=r=>(r.completed||[]).filter(card=>card.skipped===true).length;
  const busy=()=>!!(state.dirty || PanelVoice.busy() || PanelVoice.listening());
  const userName=n=>({zz_tovarishch:'zz',hanssen:'Hanssen','yixiu.ckbfans.bit':'一休',
    xingtianchunyan:'xingtian'})[n] || n;
  const names=arr=>(arr||[]).map(userName).join('、');
  const guard=(r=room)=>({session_id:r.session_id, revision:r.revision});
  const cursor=r=>JSON.stringify([r.session_id,r.week,r.phase,r.current?.topic_id,r.current?.number,r.stale,
    r.current?.execution?.scene,r.current?.execution?.manual,r.current?.execution?.legacy,r.member===r.host]);
  const post=(action,extra={})=>api('live-meeting',{...guard(),action,...extra});

  function warning(value='') {
    $('syncError').textContent=value;
    $('syncError').hidden=!value;
  }
  function assertIdentity(r) {
    if (!r || r.member!==state.user?.member) {
      throw Object.assign(Error('登录身份已变更，请重新连接。'),{signedOut:true});
    }
    return r;
  }
  function draw() {
    const active=joined(), talk=active && room.phase==='discussion';
    $('room').hidden=!state.user;
    $('meet').hidden=active;
    $('meet').textContent=!room?'重试连接':room.active ?
      room.host===room.member?'继续主持':'加入会议' : room.member==='xingtianchunyan'?'主持会议':'举手主持';
    $('chair').textContent=!room?'':active ?
      (host()?'主持中':'跟随 '+userName(room.host))+' · '+(talk?(room.index+1)+' / '+room.queue.length:'审阅') :
      room.active?userName(room.host)+' 正在主持':'本周会议尚未开始';
    $('leave').hidden=!active;
    $('leave').textContent=host()?'退出主持':'退出跟随';
    $('linkLabel').hidden=active && !talk;
    $('progress').hidden=$('tally').hidden=!talk;
    if (talk) {
      $('progress').max=room.queue.length;
      $('progress').value=room.index+1;
      const missing=room.missing||[];
      $('tally').textContent=['已表决 '+(3-missing.length)+'/3',missing.length?'待 '+names(missing):'',
        room.majority?'多数'+room.majority:'',room.busy?.length?names(room.busy)+' 录入中':'',
        room.skipped?.length?'开会前已略过 '+room.skipped.length+' 项':'',
        manualSkips(room)?'手动跳过 '+manualSkips(room)+' 项':''].filter(Boolean).join(' · ');
    }
    $('chairActions').hidden=!active || (!host()&&!room.can_takeover);
    $('advance').hidden=!host()||!talk;
    $('advance').disabled=transition || !displayed;
    $('skip').hidden=transition || !canSkip();
    $('takeover').hidden=!active || host() || !room.can_takeover;
    $('end').hidden=!host();
    $('end').textContent=talk?'提前结束':'结束会议';
    header();
  }
  function renderOpinions(r) {
    const box=$('roomOpinions');
    if (!box) return;
    const items=r.opinions || [];
    const signature=JSON.stringify(items);
    if (box.dataset.snapshot===signature) return;
    // Keep disclosure/focus intact while the poll updates other members' votes.
    box.dataset.snapshot=signature;
    box.querySelector('summary').textContent='本轮意见 · '+items.length+' 条';
    for(const node of box.querySelectorAll('.box')) node.remove();
    opinions(box,items);
  }
  async function focusTopic(id) {
    if(!/^[1-9]\d{0,14}$/.test(id))return;
    const url='https://talk.nervos.org/t/'+id;
    try {
      // Only reuse our own unpinned Talk tab. Never navigate the user's active page.
      if(Number.isInteger(tabId)){
        const t=await chrome.tabs.get(tabId).catch(()=>null);
        if(t && !t.pinned && parseTalkLocation(t.url) && (!t.pendingUrl || parseTalkLocation(t.pendingUrl)) &&
            t.windowId===(await chrome.windows.getCurrent()).id &&
            await chrome.tabs.update(tabId,{url,active:true}).catch(()=>null))return;
      }
      tabId=(await chrome.tabs.create({url,active:true})).id;
    } catch { status('原帖未能自动打开，请点击「定位原帖」。',true); }
  }
  async function review() {
    await chrome.tabs.create({url:BASE+'/#meeting-review',active:true});
    if (!state.user.build_version) status('旧版工作台请手动进入「审阅队列」。');
  }
  function preserve(topic,title,number,text) {
    const saved=add($('previous'),'div','','box');
    add(saved,'strong','#'+topic+' · '+title+' · 第 '+number+' 轮');
    add(saved,'p',text);
    $('saved').hidden=false;
  }
  async function releaseCard(follow=false) {
    await PanelVoice.detach({follow});
    const e=state.editor;
    if (e && state.dirty) preserve(e.topic,e.title,e.number,(e.choice()||'未选择表态')+'\n'+e.note.value);
    state.editor=null;
    state.dirty=false;
    displayed='';
  }
  async function display(r) {
    const moving=!!displayed && r.phase==='discussion' && !r.stale;
    await releaseCard(moving);
    page('meeting');
    if(r.phase==='review') {
      add(main,'h1','决议阶段已完成');
      if (manualSkips(r)) add(main,'p','主持人手动跳过 '+manualSkips(r)+' 项，保留原有意见，未写入新决议。','meta');
      add(main,'p','已整理 '+r.review_topics.length+' 个项目。请在工作台展开草稿、查看依据和添加批注。');
      if (r.member==='xingtianchunyan') add(main,'p','如需生成草稿，请在工作台核对周纪要后批量起草。','meta');
      button(main,'到工作台审阅草稿 ↗',()=>review(),'primary');
      if (!state.user.build_version) add(main,'p','旧版工作台请打开「上会项目」加入审阅或进入「审阅队列」。','meta');
    } else if (r.stale) {
      add(main,'h1',r.current.title);
      add(main,'p',r.warning||'评审轮次已变化，请主持人暂缓本项。','warn');
    } else {
      const p=project(r.current.topic_id);
      const info=p?.number===r.current.number && p.bucket===r.current.bucket ? p : {};
      await openProject({...info,...r.current},r);
      if ($('link').checked && !PanelProposal.browsing()) await focusTopic(r.current.topic_id);
    }
    displayed=cursor(r);
  }
  function schedule(delay) {
    clearTimeout(timer);
    if (!state.user) return;
    timer=setTimeout(poll, delay ?? (joined()?3500:15000));
  }
  function reset() {
    epoch++;
    clearTimeout(timer);
    room=null;session='';displayed='';tabId=null;lastBusy=false;
    PanelHost.sync(null);
    $('room').hidden=$('saved').hidden=true;
    $('previous').replaceChildren();
    warning();
  }
  async function leave(ended=false) {
    const was=room;
    epoch++;
    session='';
    room=null;
    transition=true;
    main.inert=$('actions').inert=$('room').inert=true;
    PanelHost.sync(null);
    if (!ended && was?.active) {
      api('live-meeting',{...guard(was),action:'heartbeat',busy:false,client_id:client}).catch(()=>{});
    }
    try {
      await releaseCard();
      tabId=null;
      page('list');
      draw();
      await refresh(false);
      status(ended?'本次会议已结束。':'已退出会议模式。');
    } catch (err) {
      if (err.signedOut) login();
      status(err.signedOut ? err.message : '已退出会议模式，列表加载失败，请点击刷新。',true);
    } finally {
      transition=false;
      main.inert=$('actions').inert=$('room').inert=state.busy;
    }
  }
  async function accept(r) {
    assertIdentity(r);
    if (joined() && (!r.active || r.session_id!==session)) {
      await leave(true);
      return;
    }
    room=r;
    warning();
    PanelHost.sync(joined()?room:null);
    if (!joined() || displayed===cursor(r)) {
      if (joined()) {
        renderOpinions(r);
        syncAgreement(r.current);
      }
      draw();
      return;
    }
    transition=true;
    draw();
    main.inert=$('actions').inert=$('room').inert=true;
    try {
      await display(r);
    } finally {
      transition=false;
      main.inert=$('actions').inert=$('room').inert=state.busy;
      draw();
    }
  }
  async function discover() {
    try { await accept(await api('live-meeting')); }
    catch (err) {
      if (err.signedOut) throw err;
      room=null;draw();warning('暂时无法获取会议，仍可异步评审。');
    } finally { schedule(); }
  }
  async function sync(background=false) {
    if (!joined()) return discover();
    const id=epoch;
    let result;
    lastBusy=busy();
    try { result=await post('heartbeat',{client_id:client,busy:lastBusy}); }
    catch(err) {
      if (err.status!==409) throw err;
      result=await api('live-meeting');
    }
    if (background && state.busy && !PanelHost.open()) { again=true; return; }
    if(id===epoch && joined()) await accept(result);
  }
  async function poll() {
    if(polling || transition || (state.busy && !PanelHost.open())) { schedule(400);return; }
    polling=true;again=false;
    const id=epoch;
    try {
      if(!state.user)return;
      if(!joined() && !document.hidden){
        const result=await api('live-meeting');
        if (id===epoch && !state.busy) await accept(result);
      } else if(joined()) {
        // Cross-card updates are serialized with editing, votes and logout.
        await sync(true);
      }
    } catch(err) {
      if(id!==epoch)return;
      if (err.signedOut) login();
      else warning('会议连接中断，正在重试。未提交内容仍在本侧栏。');
    } finally {
      polling=false;
      schedule(again?0:undefined);
    }
  }
  async function enter() {
    if (!room) return discover();
    const initial=room;
    const latest=assertIdentity(await api('live-meeting'));
    if (initial.session_id!==latest.session_id) {
      room=latest;draw();return status('会议状态已变化，请核对后重新点击。');
    }
    if (!latest.active && latest.member!=='xingtianchunyan' &&
        !await ask('举手主持本周会议？','主持人负责确认决议和切换项目。')) return;
    let user=await api('review-panel');
    if (!latest.active && !(user.meeting_topics||user.projects).length) {
      if (!await ask('刷新上会项目？','当前没有可用议程。将更新工作台已收录项目的跟帖，完成后可发起会议。'))return;
      status('正在刷新本周上会项目…');
      const scan=await api('meeting-items/refresh',{});
      if (['busy','partial','failed'].includes(scan.status)) return status(scan.message||'跟帖更新尚未完成，请稍后重载。',true);
      user=await api('review-panel');
      status();
    }
    if (user.csrf_token!==state.user.csrf_token || user.member!==latest.member || (!latest.active&&user.week!==latest.week))
      throw Object.assign(Error('账号或评审周已变化，请重新连接。'),{signedOut:true});
    state.user=user;
    let next=latest;
    if(!latest.active){
      const topics=user.meeting_topics || user.projects.map(p=>p.topic_id);
      if(!topics.length)throw Error('本周暂无议程，请先刷新上会项目。');
      next=assertIdentity(await api('live-meeting',{action:'start',topics,review_week:user.calendar?.meeting_week}));
      // Starting synchronizes this week's rounds. Fetch summaries for newly created cards.
      try {
        const updated=await api('review-panel');
        if (updated.csrf_token!==user.csrf_token || updated.member!==next.member)
          throw Object.assign(Error('登录身份已变化，请重新连接。'),{signedOut:true});
        state.user=updated;
      } catch (err) {
        if (err.signedOut) throw err;
        status('会议已开始，项目摘要暂时不可用。',true);
      }
    }
    epoch++;
    session=next.session_id;
    try { await accept(next); }
    finally { schedule(1000); }
  }
  async function beforeVote(snapshot,own) {
    const live=assertIdentity(await api('live-meeting'));
    if (!joined() || !live.active || live.session_id!==session || live.stale ||
        live.phase!=='discussion' || cursor(live)!==cursor(snapshot) || cursor(live)!==displayed) {
      schedule(0);
      throw Error('主持人已切换项目或本轮已结束，本次意见未提交。');
    }
    const previous=live.opinions.find(v=>v.username===live.member);
    const snapshotOf=v=>v?{decision:v.decision||'',note:v.note||'',
      origin_week:v.origin_week||'',updated_at:v.updated_at||'',
      ...(v.review_scene ? {review_scene:v.review_scene} : {}),
      ...(v.budget ? {budget:v.budget} : {}),
      ...(v.budget_basis ? {budget_basis:v.budget_basis} : {})}:null;
    if(JSON.stringify(snapshotOf(own))!==JSON.stringify(snapshotOf(previous)))
      throw Error('你在另一处修改过本轮意见。请先复制当前内容，退出跟随后重新加入核对。');
    return {...guard(live),expected_own:snapshotOf(own)};
  }
  function busyChanged() {
    if(joined() && !transition && busy()!==lastBusy){
      again=true;schedule(0);
    }
  }
  async function change(body) {
    epoch++;
    try { await accept(await api('live-meeting',body)); }
    finally { schedule(0); }
  }
  // The same buttons stay mounted as the meeting advances. Capture the card at
  // press time, before any poll can replace it, and again check after the sync.
  function bindCardAction(id,run) {
    const control=$(id);
    const target=()=>host() && room.current && displayed===cursor(room) &&
      room.member===state.user?.member && (id!=='skip' || canSkip()) ?
      JSON.stringify([epoch,cursor(room),room.member,room.index,room.current.bucket,room.revision]) : null;
    const changed=()=>status('会议进度已变化，请核对当前项目后再操作。',true);
    let pointer,keyboard;
    control.addEventListener('pointerdown',event=>{
      if (event.isPrimary && event.button===0) pointer=target();
    });
    control.addEventListener('pointercancel',()=>{pointer=null});
    control.addEventListener('keydown',event=>{
      if (event.key!=='Enter' && event.key!==' ') return;
      if (event.repeat) { event.preventDefault(); return; }
      keyboard=target();
    });
    control.onclick=event=>{
      // Screen readers may activate the focused button without a down event.
      const expected=event.detail || event.pointerType ? pointer :
        keyboard===undefined ? target() : keyboard;
      keyboard=pointer=undefined;
      return task(async()=>{
        if (!expected || expected!==target()) return changed();
        await sync();
        if (expected!==target()) return changed();
        const request=await run(room);
        if (!request) return;
        if (expected!==target()) return changed();
        await change(request);
      });
    };
  }
  async function skipCurrent(current) {
    const editing=new Set(current.busy||[]);
    if (busy()) editing.add(current.member);
    if (editing.size && !await ask('仍有人录入，跳过本项？',
      names([...editing])+' 正在录入或有未提交内容。跳过 #'+current.current.topic_id+' 不会提交意见或写入决议。')) return;
    return {...guard(current),action:'skip',token:current.token,force:editing.size>0};
  }
  async function switchScene(snapshot, scene) {
    if (!host() || !Object.hasOwn(PanelHost.scenes, scene)) return;
    const current = assertIdentity(await api('live-meeting'));
    if (!current.active || current.stale || current.host!==current.member ||
        cursor(current)!==cursor(snapshot) || cursor(current)!==displayed) {
      schedule(0);
      throw Error('主持人、项目或评审事项已变化，请刷新核对。');
    }
    if (current.current.execution.scene===scene && !current.current.execution.legacy) return;
    if (busy() || current.busy?.length) throw Error('仍在录入，请先提交意见或结束听写，稍后再切换。');
    const text = '将当前项目调整为「'+PanelHost.scenes[scene]+'」，所有参会者同步切换。原有表态将归档，需要重新表决。';
    if (await ask('切换评审事项？',text)) {
      await change({...guard(current),token:current.token,action:'scene',review_scene:scene});
    }
  }
  function setup() {
    $('meet').onclick=()=>task(enter);
    $('link').onchange=()=>{
      if (joined() && room.current && $('link').checked) task(()=>focusTopic(room.current.topic_id));
    };
    $('leave').onclick=()=>task(async()=>{
      if(host() && !await ask('退出主持？','会议会保留。可重新加入，主持人离线 90 秒后其他成员可接替。'))return;
      await leave();
    });
    bindCardAction('advance',current=>PanelHost.confirm(current));
    bindCardAction('skip',skipCurrent);
    $('takeover').onclick=()=>task(async()=>{
      if(room.can_takeover && await ask('接替主持？','你将接替已离线的主持人。'))
        await change({...guard(),action:'takeover'});
    });
    $('end').onclick=()=>task(async()=>{
      if(!host()) return;
      const target=room;
      const remaining=target.queue.length-target.index;
      if(await ask(remaining?'提前结束会议？':'结束本次会议？',
          [remaining?'还有 '+remaining+' 个项目将暂缓。':'请确认工作台草稿已经审阅。',
           target.busy.length?'仍在录入或尚未提交的成员有 '+names(target.busy):''].join(' '))) {
        await change({...guard(target),action:'end',force:!!(remaining||target.busy.length)});
      }
    });
    document.addEventListener('visibilitychange',()=>{if (!document.hidden) schedule(0);});
  }
  window.PanelMeeting={setup,joined,current:()=>joined()?room:null,switchScene,switching:()=>transition,reset,discover,refresh:sync,opinions:renderOpinions,preserve,
    beforeVote,busyChanged,afterVote:()=>schedule(0)};
})();
