'use strict';

const RAILWAY = 'https://spark-workbench-pilot-production.up.railway.app';
const storePanelId = 'fkdbkeddijpafgflnjnmapilkhnagkca';
const workbenchSites = new Set([RAILWAY, 'https://workbench.nervospark.org']);
// Pinned for the document lifetime. Another window's preference must never
// retarget a pending request, a login, a draft or an existing ballot.
let BASE = '';
const $ = id => document.getElementById(id);
const main = $('main'), actions = $('actions');
const sitePicker = $('workbenchOrigin');
const tourLaunchers = document.querySelectorAll('[data-spark-tour="panel"]');
const taskControls = [main, actions, sitePicker, $('room'), $('home'), $('reload'), $('follow'), $('logout'), ...tourLaunchers];
const labels = {pending:'Pending', in_progress:'In-Progress', pre_review:'预审项目'};
const state = {
  user:null, drafts:[], filter:'todo', view:'list', id:null, topic:null,
  follow:true, dirty:false, busy:false, talk:null, pendingFollow:false
};

function add(parent, tag, text='', cls='') {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  el.textContent = text;
  parent.append(el);
  return el;
}
function button(parent, label, run, cls='') {
  const el = add(parent, 'button', label, cls);
  el.type = 'button';
  el.onclick = () => task(run);
  return el;
}
function fold(parent, label) {
  const d = add(parent, 'details');
  add(d, 'summary', label);
  return d;
}
function status(text='', error=false) {
  $('notice').className = error ? 'error' : '';
  $('notice').textContent = text;
  $('notice').hidden = !text;
}
function ask(title, text) {
  const dialog = $('confirm');
  $('question').textContent = title;
  $('info').textContent = text;
  dialog.returnValue = '';
  return new Promise(resolve => {
    dialog.onclose = () => resolve(dialog.returnValue === 'yes');
    dialog.showModal();
  });
}
async function task(fn) {
  if (state.busy || PanelMeeting.switching()) return;
  state.busy = true;
  for (const el of taskControls) el.inert = true;
  status();
  try {
    await fn();
  } catch (e) {
    if (e.signedOut) login();
    status(e.message, true);
  } finally {
    for (const el of taskControls) el.inert = false;
    state.busy = false;
    if (state.pendingFollow) {
      state.pendingFollow = false;
      readTalk();
    }
  }
}

async function chooseInitialSite() {
  try {
    const stored = await chrome.storage?.local?.get('workbenchOrigin');
    const site = stored?.workbenchOrigin === undefined ? RAILWAY : stored.workbenchOrigin;
    if (!workbenchSites.has(site)) throw Error();
    BASE = site;
    sitePicker.value = site;
    sitePicker.title = site;
  } catch {
    main.textContent = '请在上方选择工作台入口。';
    throw Error('无法读取上次选择的入口，已暂停连接。');
  } finally {
    sitePicker.disabled = false;
  }
}
function ensureCanSwitch() {
  if (PanelMeeting.joined() || PanelMeeting.switching()) throw Error('请先退出会议模式，再切换入口。');
  if (PanelVoice.listening() || PanelVoice.busy()) throw Error('请先结束语音，等待转写完成。');
  if (state.dirty) throw Error('请先处理尚未提交的意见，再切换入口。');
}
sitePicker.onchange = () => {
  const target = sitePicker.value;
  sitePicker.value = BASE;
  if (target===BASE || !workbenchSites.has(target)) return;
  return task(async()=>{
    ensureCanSwitch();
    const warning = $('saved').hidden ? '' : '本次侧栏保留的未提交意见会清空，请先复制留存。';
    const installHint = target!==RAILWAY && chrome.runtime?.id!==storePanelId
      ? '新域名仅支持商店正式扩展提交评审。解压试装请取消并继续使用 Railway 原站。' : '';
    if (!await ask('切换工作台入口？', warning+installHint+'侧栏将重新加载并使用 '+new URL(target).hostname+
        ' 的独立登录会话。切换后请核对委员身份。其他已打开的侧栏保持原入口。')) return;
    ensureCanSwitch();
    try {
      await chrome.storage.local.set({workbenchOrigin:target});
    } catch {
      throw Error('无法保存入口，未切换工作台。');
    }
    document.body.inert = true;
    location.reload();
  });
};

// Business requests originate here. Logout is sent from a dedicated same-origin workbench tab.
const readable = new Set(['review-panel','review-panel/detail','drafts','meeting-items/opinions','live-meeting','voice','voice/vocabulary']);
const writable = new Set(['meeting-items/opinions','meeting-items/scene','meeting-items/continuity','meeting-items/refresh','live-meeting','live-meeting/suggest',
                          'voice','voice/polish','voice/vocabulary']);
async function api(path, body, csrf) {
  if (!workbenchSites.has(BASE)) throw Error('请先选择工作台入口。');
  if (!(body ? writable : readable).has(path.split('?')[0])) throw Error('未支持的操作');
  const timeout=path==='meeting-items/refresh'?180000:path==='live-meeting/suggest'?140000:path==='voice/polish'?75000:20000;
  const options = {credentials:'include', cache:'no-store', redirect:'error', signal:AbortSignal.timeout(timeout)};
  if (body) {
    options.method = 'POST';
    options.body = JSON.stringify(body);
    options.headers = {'Content-Type':'application/json', 'X-CSRF-Token':csrf||state.user.csrf_token};
  }
  const res = await fetch(BASE + '/api/' + path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const wrongInstall = res.status===403 && data.error==='请求来源不匹配' &&
      BASE!==RAILWAY && chrome.runtime?.id!==storePanelId;
    const err = Error(wrongInstall ? '试装版请切回 Railway 原站，核对登录身份和提交记录。' :
      data.error || '工作台请求失败，请刷新核对 · ' + res.status);
    err.status = res.status;
    err.signedOut = res.status === 401 || (res.status === 403 && /CSRF|请先登录|请先绑定委员会账号/.test(err.message));
    throw err;
  }
  return data;
}
function scanTime(info) {
  const el=$('scanTime');
  el.hidden=!info;
  if (!info) {el.textContent=''; return}
  const last=new Date(info.last_success_at||'');
  const stamp=Number.isFinite(last.valueOf())?'论坛快照 '+last.toLocaleString('zh-CN',{
    timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'
  })+' 北京时间':info.has_snapshot?'快照时间未知':'暂无完整论坛快照';
  const label=info.running?(info.source==='meeting_items'?'更新跟帖中':'扫描中'):
    ({failed:'上次扫描失败',partial:'上次部分失败'})[info.last_status];
  el.classList.toggle('warn',!!label&&!info.running);
  el.textContent=[stamp,label].filter(Boolean).join(' · ');
  el.title=(!info.running&&label&&info.last_error)||'重载只读取工作台数据，扫描新提案请使用工作台网页。';
}
function header() {
  const user = state.user;
  PanelProposal.sync();
  $('member').hidden = !user;
  scanTime(user?.refresh_status);
  $('home').textContent = !user ? 'Spark 委员会' : state.view === 'list' ? '我的待办' : '‹ 我的待办';
  $('who').textContent = user ? user.member + (user.can_vote ? '' : ' · 联络员') : '';
  const speaking = PanelVoice.listening() || PanelVoice.busy();
  const lock = state.dirty || PanelMeeting.joined() || speaking;
  globalThis.SparkTour?.bind({surface:'panel', account:user?.member || '',
    role:user ? (user.can_vote ? 'voter' : 'liaison') : 'unknown'});
  // Practice uses a separate dialog. Keep the real editor, vote and amount mounted.
  for (const launcher of tourLaunchers) {
    launcher.hidden = !globalThis.SparkTour || PanelMeeting.joined();
    launcher.disabled = speaking;
    launcher.title = speaking ? '请先结束语音输入，等待处理完成。' : '打开实景练习，使用虚构提案，不提交真实评审';
  }
  $('home').disabled = PanelMeeting.joined();
  $('home').textContent = PanelMeeting.joined() ? '会议模式' : $('home').textContent;
  $('follow').hidden = !user || PanelMeeting.joined();
  $('follow').textContent = lock ? '已锁定' : state.follow ? '跟随 Talk' : '已暂停跟随';
  $('follow').disabled = lock;
  $('follow').setAttribute('aria-pressed', String(state.follow && !lock));
  const talk = state.talk;
  $('place').textContent = user && talk && talk.topicId === state.topic ? '当前第 ' + talk.floor + ' 楼' :
    state.dirty ? '尚未提交' : user ? (state.editor?.week||user.week) + ' 起' : '';
}
function page(view, id=null, topic=null) {
  Object.assign(state, {view, id, topic, dirty:false});
  main.replaceChildren();
  actions.replaceChildren();
  actions.hidden = true;
  main.scrollTop = 0;
  header();
}
function login() {
  PanelMeeting.reset();
  PanelVoice.reset();
  state.user = null;
  state.editor = null;
  state.drafts = [];
  state.filter = 'todo';
  page('login');
  add(main,'h1','连接委员会工作台');
  add(main,'p','请在工作台窗口中用已绑定的钱包签名。完成后可关闭窗口，直接在论坛旁评审。');
  button(main,'打开钱包登录',async () => {
    await chrome.windows.create({url:BASE+'/', type:'popup', width:660, height:800});
    status('登录后点击重载，或返回此侧栏。');
  },'primary');
  add(main,'p','侧栏使用所选入口的登录会话。切换入口后可能需要重新登录。请使用同一 Chrome 配置并允许扩展访问所选网站。','meta');
}
async function canLeave() {
  if ((state.dirty || PanelVoice.listening() || PanelVoice.busy()) &&
      !await ask('离开当前项目？','将停止语音并放弃当前未提交的内容。')) return false;
  await PanelVoice.detach();
  return true;
}
async function freshPanel() {
  const user=await api('review-panel');
  if(!user.calendar?.rollover_due || !user.csrf_token || !user.member)return user;
  if(state.user && (state.user.member!==user.member||state.user.csrf_token!==user.csrf_token))return user;
  // Synchronize only the local agenda. A read, a reload or a timer cannot cast a ballot.
  await api('meeting-items/continuity',{},user.csrf_token);
  return api('review-panel');
}
async function load() {
  const user = await freshPanel();
  if (!user.member || !user.csrf_token || !Array.isArray(user.projects)) throw Error('工作台需要更新到 2.22.0 或以上');
  if (state.user && (state.user.csrf_token !== user.csrf_token || state.user.member!==user.member)) login();
  // Each agenda topic counts once. Multiple replies for that topic can still
  // require separate reviews, so pending drafts have their own identity.
  user.projects = [...new Map(user.projects.map(p=>[p.topic_id,p])).values()];
  user.tasks = taskGroups(user);
  if (!user.tasks && state.filter==='waiting') state.filter='todo';
  state.user = user;
  state.drafts = [];
  if (user.tasks) {
    // Same identity and snapshot as the agenda. No need to download the draft bodies.
    state.drafts=user.tasks.review.map(row=>({
      id:row.draft_id, topic_id:row.topic_id, title:row.title, reply_week:row.week, reply_number:row.number
    }));
    return;
  }
  if (!PanelMeeting.joined()) {
    // The meeting is usable even when draft retrieval is unavailable.
    try {
      const pending = (await api('drafts?status=pending')).drafts || [];
      state.drafts = [...new Map(pending.map(d=>[d.id,d])).values()];
    }
    catch (err) { if (err.signedOut) throw err; status('待审稿暂时无法读取，仍可参会。',true); }
  }
}
const project = topic => state.user.projects.find(p=>p.topic_id===topic);
// Optional discussion changes which tasks are due, never who can vote.
const needsVote = p => state.user.can_vote && !p.closed && !p.archived &&
  p.review_optional!==true && (!p.voted || (p.warning && p.inherited));
const liaison = () => state.user.member==='xingtianchunyan' && state.user.can_vote===false;
// An older server may send a floor even for an already answered post.
const needsFollowup = p => liaison() && !p.closed && !p.archived && p.followup_required===true;
const followupLabel = p => p.followup_deferred===true ? '已暂缓 · 仅跟进' : '仅跟进';
// The board may already show a new phase before its first round has synced.
const awaitingRound = p => p.closed===true && p.number===0 && !p.archived;
function agendaLabel(p) {
  if (awaitingRound(p)) return p.agenda_label || '待同步';
  if (p.closed || p.archived) return '';
  return p.agenda_label || (p.review_optional===true ? '可选评审' : p.execution?.needs_reply===true ? '需回复' : '');
}
function agendaNote(parent,p) {
  if(p.review_change)add(parent,'p',p.review_change,'warn');
  const label=agendaLabel(p);
  if (!label) return;
  const note=add(parent,'div','','agenda-note');
  add(note,'strong',label,p.followup_kind==='pending_timeout'?'warn':p.review_optional===true?'meta':'accent');
  if (p.agenda_hint && p.agenda_hint!==label && p.agenda_hint!==p.execution?.reason)
    add(note,'span',p.agenda_hint);
  if (p.followup_kind==='pending_timeout' && TalkBrief.number(p.followup_floor))
    floorLink(note,p.topic_id,p.followup_floor,'核对委员会要求 #'+p.followup_floor);
}
const reply = d => '回复 #' + (d.reply_number || d.id);

// The server decides which round is actionable. In particular, leaving a note
// isn't a vote, and a deadline expiring isn't an approval. Keep historic servers
// on the previous list rather than inferring either status from a missing field.
function taskGroups(user) {
  const t=user.tasks;
  if (!t || !['vote','review','followup','waiting'].every(k=>Array.isArray(t[k]))) return null;
  const seen=new Set(), groups={};
  for (const key of ['vote','review','followup','waiting','reviewed']) {
    const rows=Array.isArray(t[key]) ? t[key] : [];
    groups[key]=rows.filter(row=>{
      if (!row || (key==='vote' && !user.can_vote) ||
          (key==='followup' && (user.member!=='xingtianchunyan' || user.can_vote!==false))) return false;
      const draft=row.kind==='review';
      if (draft ? !Number.isSafeInteger(row.draft_id) || !TalkBrief.number(row.draft_id) :
          !TalkBrief.number(row.topic_id)) return false;
      const identity=draft ? 'draft-'+row.draft_id : 'topic-'+row.topic_id;
      if (seen.has(identity)) return false;
      seen.add(identity);
      return true;
    });
  }
  return groups;
}

function taskSection(group, label, rows) {
  if (!rows.length) return;
  const section=add(main,'section','','task-section');
  section.dataset.group=group;
  add(section,'h2',label+' · '+rows.length);
  for (const row of rows) {
    const topic=String(row.topic_id), p=project(topic);
    const draft=row.kind==='review', current=topic===state.talk?.topicId;
    // The existing handoff only accepts drafts pending for this member.
    // Never steer a "waiting"/"reviewed" row to a different pending draft.
    const open=draft ? (group==='review' ? ()=>openDraft(row.draft_id) : null) :
      p && (()=>openProject(p));
    const box=add(section,'div','','card task-card'+(current?' current':''));
    const content=open ? button(box,'',open) : add(box,'div');
    add(content,'strong',row.title || '#'+topic);
    const number=draft?'回复 #'+(row.number || row.draft_id):row.number && '第 '+row.number+' 轮';
    const meta=[current && '当前帖子',TalkBrief.number(topic) && row.title!=='#'+topic && '#'+topic,
      draft ? row.week : labels[p?.bucket],number,
      !draft && p && (p.review_week ? '续评 · '+p.review_week : p.review_change || agendaLabel(p))];
    add(content,'small',meta.filter(Boolean).join(' · '));
    if (row.status) add(content,'span',row.status,'task-status');
    if (row.next) add(content,'span',(group==='reviewed'?'到工作台':'')+row.next,'task-next');
    if (!draft && p?.warning) add(content,'small',p.warning,'warn');
    if (liaison()) {
      if (Array.isArray(row.missing) && row.missing.length)
        add(content,'small',(draft?'未审人':'缺票人')+' · '+row.missing.join('、'),'warn');
      if (Array.isArray(row.automatic) && row.automatic.length)
        add(content,'small','超期自动已阅 · '+row.automatic.join('、'));
    }
    if (group==='followup' && p) {
      const floor=TalkBrief.number(p.followup_floor || p.floor);
      if (floor) floorLink(box,topic,floor,'#'+floor+(p.followup_kind==='pending_timeout'?' 补充要求':floor==='1'?' 主帖':' 申请人'));
    }
  }
}

function list() {
  state.editor=null;
  page('list');
  const cal = state.user.calendar;
  if(cal?.periods?.length){
    const e=cal.periods.find(x=>x.week===cal.meeting_week)||cal.periods[0];
    const label={soon:'例会即将开始',overdue:'已过计划时间 · 继续异步评审',scheduled:'本期例会',
      cancelled:'例会取消 · 继续异步评审',finished:'本期已结束',live:'会议中'}[e.status];
    add(main,'p',label+' · '+e.planned.replace('T',' ')+' 北京时间',e.status==='soon'?'accent':'meta');
    for(const old of cal.periods.slice(1).filter(v=>v.status==='cancelled'&&v.week!==e.week))
      add(main,'p',old.week+' 期会议取消 · 继续异步评审','meta');
  }
  const cards = state.user.projects;
  const groups=state.user.tasks;
  const due = cards.filter(liaison() ? needsFollowup : needsVote);
  const total=groups ? groups.vote.length+groups.review.length+groups.followup.length : due.length+state.drafts.length;
  const nav = add(main,'nav');
  const tabs=[['todo','待办 '+total],['all','全部项目'],['done','已处理']];
  if (groups) {
    nav.className='task-tabs';
    tabs.splice(1,0,['waiting','等待他人 '+groups.waiting.length]);
  }
  for (const [value,title] of tabs) {
    const tab = button(nav,title,()=>{state.filter=value;list()},'flat');
    tab.setAttribute('aria-pressed', String(value===state.filter));
  }
  const optional=cards.filter(p=>p.review_optional===true && !p.closed && !p.archived).length;
  if (optional && ['todo','all'].includes(state.filter)) {
    add(main,'p','本周上会 '+cards.length+' 项，含 '+optional+' 项可选评审。'+
      (state.filter==='todo'?'点击「全部项目」查看完整名单。':''),'meta');
  }
  if (groups && state.filter==='todo') {
    taskSection('vote','待我表决',groups.vote);
    taskSection('followup','申请人跟进',groups.followup);
    taskSection('review','待我核稿',groups.review);
    if (!total) {
      add(main,'h2','暂时没有待办');
      add(main,'p',groups.waiting.length?'可切到「等待他人」核对进度。':'从「全部项目」查看本周进展和委员意见。','meta');
    }
  } else if (groups && state.filter==='waiting') {
    taskSection('waiting','等待他人',groups.waiting);
    if (!groups.waiting.length) add(main,'h2','暂无等待事项');
  } else {
    if (groups && state.filter==='done') taskSection('reviewed','核稿记录',groups.reviewed);
    listProjects(cards,due);
  }
  const active = project(state.talk?.topicId);
  if (active) {
    actions.hidden=false;
    button(actions,'继续当前帖子 →',()=>openProject(active),'primary');
  }
}
function listProjects(cards,due) {
  const waiting=new Set(state.user.tasks?.waiting.filter(row=>row.kind==='vote').map(row=>String(row.topic_id)));
  const items = state.filter==='todo' ? due : state.filter==='all' ? cards :
    cards.filter(p=>!awaitingRound(p) && !waiting.has(p.topic_id) &&
      (p.closed || (p.voted && !needsVote(p) && !needsFollowup(p))));
  function card(topic,title,detail,open) {
    const current = topic===state.talk?.topicId;
    const el = button(main,title,open,'card'+(current?' current':''));
    add(el,'small',(current?'当前帖子 · ':'') + detail);
  }
  if (items.length) {
    const heading = state.filter!=='todo' ? '本周项目' : liaison() ? '申请人跟进' : '待表决';
    add(main,'h2',heading+' · '+items.length);
    for (const p of items) {
      if (awaitingRound(p)) {
        card(p.topic_id,p.title,labels[p.bucket]+' · '+agendaLabel(p),()=>openProject(p));
        continue;
      }
      const parts=[labels[p.bucket],p.review_week?'续评 · '+p.review_week:(p.review_change||agendaLabel(p)) || PanelHost.scenes[p.execution?.scene], '第 '+p.number+' 轮'];
      if (needsFollowup(p)) {
        const current=p.topic_id===state.talk?.topicId;
        const box=add(main,'div','','card followup'+(current?' current':''));
        const open=button(box,'',()=>openProject(p));
        add(open,'span',p.title).title=p.title;
        add(open,'small',[current?'当前帖子':'',parts[0],parts[1],followupLabel(p),p.own_status,p.warning].filter(Boolean).join(' · '));
        // A separate link keeps opening the forum distinct from opening the editor.
        const floor=TalkBrief.number(p.followup_floor || p.floor);
        if (floor) floorLink(box,p.topic_id,floor,'#'+floor+(p.followup_kind==='pending_timeout'?' 补充要求':floor==='1'?' 主帖':' 申请人'));
      } else {
        if (p.own_status) parts.push(p.own_status,p.closed?'已发布':p.warning||(p.floor?'申请人 #'+p.floor:''));
        else parts.push(p.closed?'已发布':p.warning||(p.voted?'已表决':p.floor?'申请人 #'+p.floor:''));
        card(p.topic_id,p.title,parts.filter(Boolean).join(' · '),()=>openProject(p));
      }
    }
  }
  if (state.filter==='todo' && state.drafts.length) {
    add(main,'h2','待审稿 · '+state.drafts.length);
    for (const d of state.drafts) card(String(d.topic_id),d.title,
      [d.reply_week,reply(d),d.my_approval?'已同意，待完成':'待审阅'].join(' · '),()=>openDraft(d.id));
  }
  if (!items.length && (state.filter!=='todo'||!state.drafts.length) &&
      !(state.filter==='done' && state.user.tasks?.reviewed.length)) {
    add(main,'h2',state.filter==='todo'?'暂时没有待办':'暂无项目');
    if (state.filter==='todo') add(main,'p','从「全部项目」查看本周进展和委员意见。','meta');
  }
}
function floorLink(parent,topic,floor,label) {
  const id=TalkBrief.number(topic), n=TalkBrief.number(floor);
  if (!id || !n) return null;
  const link=add(parent,'a',label || '#'+n,'talk-floor');
  link.href='https://talk.nervos.org/t/'+id+'/'+n;
  link.target='_blank';
  link.rel='noopener noreferrer';
  link.title='在 Nervos Talk 定位第 '+n+' 楼';
  link.onclick=async event=>{
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    try { await focusTalkFloor(id,n); }
    catch { status('定位失败，请重试或右键打开楼层链接。',true); }
  };
  return link;
}

// Never submit, detach the editor or switch the active vote to follow a reference.
function linkedText(parent,topic,text,ownFloor='') {
  for (const part of TalkBrief.references(text,topic)) {
    if (!part.floor || part.floor===ownFloor || !floorLink(parent,topic,part.floor,part.text.startsWith('https:')?'#'+part.floor:part.text))
      parent.append(part.text);
  }
}

function briefRows(parent,topic,rows) {
  if (!rows.length) return;
  const list=add(parent,'div','','brief-list');
  for (const {floor,label,text,url} of rows) {
    const row=add(list,'div','','brief-row');
    if (floor) floorLink(row,topic,floor);
    if (label) add(row,'span',label,'brief-label');
    if (url) {
      const link=add(row,'a',text+' ↗','link');
      link.href=url;
      link.target='_blank';
      link.rel='noopener noreferrer';
    } else if (text) linkedText(add(row,'span','','brief-text'),topic,text,floor);
  }
}

function reviewHistory(box,topic,ex) {
  const kinds={payment:'拨款申请',review:'评审申请',question:'追问',progress:'进度更新',supplement:'补充材料'};
  const legacy={milestone:'评审或拨款',final:'最终评审或尾款',progress:'提问或跟进'};
  const states={open:'待处理',waiting:'等补充',acknowledged:'已阶段回复'};
  const label=row=>Object.hasOwn(kinds,row.kind) ? kinds[row.kind] :
    Object.hasOwn(legacy,row.scene) ? legacy[row.scene] : '相关帖子';
  const rows=TalkBrief.reviewItems(ex,topic);
  const primary=TalkBrief.number(ex.request_floor);
  if (primary) {
    const head=add(box,'div','','review-focus');
    const line=add(head,'div','本轮事项','row');
    floorLink(line,topic,primary);
    const item=rows.find(row=>row.floor===primary);
    if (item) add(line,'span',label(item),'brief-label');
    if (ex.reason) linkedText(add(head,'p','','meta'),topic,ex.reason);
  } else if (ex.reason) linkedText(add(box,'p','','meta'),topic,ex.reason);

  function list(items,title) {
    if (!items.length) return;
    const parent=title ? fold(box,title+' · '+items.length) : box;
    const group=add(parent,'div','','brief-list review-list');
    for (const item of items) {
      const row=add(group,'div','','review-item');
      const head=add(row,'div','','row');
      if (item.floor) floorLink(head,topic,item.floor);
      add(head,'span',label(item),'brief-label');
      if (Object.hasOwn(states,item.status)) add(head,'span',states[item.status],'review-state');
      if (item.text) add(row,'div',item.text,'brief-text');
      const links=new Map();
      for (const [key,name] of [['origin_floor','原帖'],['reply_floor','回复'],['payment_floor','拨款']]) {
        const value=item[key];
        if (!['number','string'].includes(typeof value)) continue;
        const n=TalkBrief.number(value);
        if (n && n!==item.floor) links.set(n,links.has(n)?links.get(n)+'及'+name:name);
      }
      if (item.resolution || links.size) {
        const note=add(row,'div',item.resolution || '','row meta');
        for (const [floor,name] of links) floorLink(note,topic,floor,name+' #'+floor);
      }
    }
  }
  const reference=r=>r.status==='reference' && r.floor!==primary;
  list(rows.filter(r=>r.status!=='handled' && !reference(r)));
  list(rows.filter(r=>r.status==='handled'),'已处理');
  list(rows.filter(reference),'参考记录');
}

function applicantBrief(parent,p,summary,execution=p.execution) {
  const topic=String(p.topic_id), floor=TalkBrief.number(p.floor);
  // The panel list can have a floor without a preview. Never substitute the
  // primary request, which may concern a different post, or an archived round.
  const excerpt=TalkBrief.brief(summary) || TalkBrief.brief(p.update) ||
    (!p.archived && TalkBrief.brief(TalkBrief.samePost(execution,topic,floor)));
  if (!excerpt && !floor) return;
  const box=add(parent,'div','','box applicant-brief');
  if (floor) floorLink(box,topic,floor,'#'+floor+(floor==='1'?' 主帖':' 申请人更新'));
  else add(box,'span',p.update?'申请人更新':'项目摘要','brief-label');
  if (excerpt) add(box,'span',excerpt,'brief-text');
}

function title(p, caption) {
  add(main,'h1',p.title || '#'+p.topic_id);
  const row=add(main,'div','','row meta');
  add(row,'span',caption);
  if (String(p.floor)!=='1') floorLink(row,p.topic_id,1,'#1 主帖');
}
function opinions(parent,items) {
  for (const v of items) {
    const box=add(parent,'div','','box');
    add(box,'strong',[v.username,v.decision||'留言',v.budget && (globalThis.PartialSettlement?.label(v)||'建议 '+v.budget),v.counted_as?'计入'+v.counted_as:'',v.origin_week?'沿用 '+v.origin_week:''].filter(Boolean).join(' · '));
    if(v.note) add(box,'p',v.note);
  }
}
function markDirty(value=true) {
  state.dirty=value;
  header();
  PanelMeeting.busyChanged();
}
// The server owns local-calendar conversion and reminder simulation. Do not
// turn loosely worded deadlines into Date objects in the browser's time zone.
function agreementCard(slot, topic, agreement) {
  const text = value => typeof value==='string' ? value.trim() : '';
  const {status, status_label, original, timezone, beijing, first_due, notice, evidence, simulation} = agreement;
  const heading=add(slot,'div','','schedule-head');
  add(heading,'strong','更新约定');
  const tone=status==='confirmed'?'accent':['conflict','proposed','legacy'].includes(status)?'warn':'meta';
  add(heading,'span',text(status_label)||'待核对',tone);
  function row(where,label,value,cls=''){
    const line=add(where,'div','','schedule-row');
    add(line,'span',label,'meta');
    add(line,'span',text(value)||'未确定',cls);
  }
  row(slot,'原约定',text(original)||'尚未记录');
  if (text(timezone) && !text(original).includes(text(timezone))) row(slot,'原时区',timezone);
  row(slot,'北京时间',beijing,'schedule-beijing');
  row(slot,'首次更新',first_due);
  if (text(notice)) add(slot,'p',text(notice),status==='conflict'?'warn':'meta');
  const sim=simulation || {};
  const details=fold(slot,'查看依据与提醒模拟');
  add(details,'p','只读模拟 · 北京时间 · 不自动发送','meta');
  row(details,'上次更新',sim.last_update);
  if (text(sim.period)) row(details,'报告期末',sim.period);
  row(details,'应更新',sim.due);
  const grace=sim.grace_days;
  row(details,'宽限期',Number.isSafeInteger(grace) && grace>0 ? grace+' 天':'');
  row(details,'模拟提醒',sim.remind_at);
  if (text(sim.as_of)) row(details,'模拟截至',sim.as_of);
  if (text(sim.note)) add(details,'p',text(sim.note),'meta');
  for (const item of Array.isArray(evidence)?evidence:[]) {
    const n=item?.post_number;
    if (item?.topic_id!=null && String(item.topic_id)!==String(topic)) continue;
    if (!['number','string'].includes(typeof n) || !TalkBrief.number(n)) continue;
    const source=add(details,'div','','schedule-evidence');
    floorLink(source,topic,n);
    add(source,'span',(text(item.label)||'来源')+(item.selected===true?' · 已引用':''),'meta');
    if (text(item.summary)) add(source,'p',text(item.summary));
  }
}

// A changed agreement must not reopen a ballot or replace a live note.
const agreementViews = new WeakMap();
function syncAgreement(current) {
  if (current?.bucket!=='in_progress' || !current.execution) return;
  for (const box of document.querySelectorAll('.execution')) {
    const view=agreementViews.get(box);
    if (view && view.topic===String(current.topic_id)) view.render(current.execution.update_agreement);
  }
}
async function switchAsyncScene(topic,week,data,scene) {
  const {scene_edit:edit,number,execution}=data;
  if (!Object.hasOwn(PanelHost.scenes,scene) || (scene===execution.scene && !execution.legacy)) return;
  const editor=state.editor, user=state.user;
  function check() {
    if (PanelMeeting.joined() || state.editor!==editor || editor?.topic!==topic || editor.week!==week ||
        editor.number!==number || user!==state.user || user.member!==data.username)
      throw Error('项目、身份或评审轮次已变化，请刷新后核对。');
    if (state.dirty || PanelVoice.listening() || PanelVoice.busy())
      throw Error('请先结束语音输入，提交或保存正在编辑的意见后再切换。');
  }
  check();
  const message=[
    '#'+topic+' · '+week+' 起 · 第 '+number+' 轮',
    '将「'+PanelHost.scenes[execution.scene]+'」切换为「'+PanelHost.scenes[scene]+'」，所有委员将进入新一轮评审。',
    edit.has_opinions?'原表态与留言将归档，请委员重新评审。':'',
    main.querySelector('.practice [aria-pressed="true"]')?'本页模拟选择和金额将清空，不会提交表决。':''
  ].filter(Boolean).join('\n');
  if (!await ask('切换评审事项？',message)) return;
  check();
  const result=await api('meeting-items/scene',{topic_id:topic,week,number,token:edit.token,review_scene:scene});
  // Once saved, retire the old ballot even if reloading the project fails.
  await PanelVoice.detach();
  state.editor=null;
  page('project',topic,topic);
  status('已切换，正在读取新一轮评审…');
  try {
    await load();
    if (user.csrf_token!==state.user.csrf_token || user.member!==state.user.member)
      throw Object.assign(Error('登录身份已变化，请重新连接。'),{signedOut:true});
    const next=project(topic);
    if (!next || next.closed || next.archived || next.bucket!=='in_progress' ||
        (next.review_week || state.user.week)!==week || next.number!==result.number ||
        next.number<=number || next.execution?.scene!==scene) throw Error('当前事项已变化');
    await openProject(next);
    status('已切换到「'+PanelHost.scenes[scene]+'」 · 第 '+next.number+' 轮');
  } catch (error) {
    if (error.signedOut) throw error;
    throw Error('切换已保存，请刷新核对最新项目和轮次，勿重复提交。');
  }
}
function executionSummary(ex, meeting, topic, parent=main, showAgreement=true, edit=null) {
  const box=add(parent,'section','','box execution');
  add(box,'strong',ex.legacy ? '本轮沿用旧版表决' : PanelHost.scenes[ex.scene] || '请核对评审事项','accent');
  if (ex.legacy) add(box,'p','切换到新评审事项后需重新表决。','meta');
  if (ex.manual) add(box,'small','已手动调整');
  if (edit?.blocked) add(box,'p',edit.blocked,'meta');
  else if (meeting ? meeting.host === meeting.member : edit?.switchScene) {
    const row=add(box,'div','','row');
    const select=add(row,'select');
    select.setAttribute('aria-label','调整评审事项');
    for (const [key,label] of Object.entries(PanelHost.scenes)) add(select,'option',label).value=key;
    select.value=ex.scene;
    const change=button(row,meeting?'切换':'切换事项',()=>meeting ?
      PanelMeeting.switchScene(meeting,select.value) : edit.switchScene(select.value));
    change.disabled=!ex.legacy;
    select.onchange=()=>{change.disabled=!select.value || (!ex.legacy && select.value===ex.scene);};
  }
  if (ex.manual && ex.suggested_scene !== ex.scene && PanelHost.scenes[ex.suggested_scene])
    add(box,'p','原建议 · '+PanelHost.scenes[ex.suggested_scene],'meta');
  reviewHistory(box,topic,ex);
  if (ex.waiting && !ex.reason?.includes('等待申请人补充材料')) add(box,'p','等待申请人补充材料','meta');
  if (ex.recommendation) linkedText(add(box,'p','','meta'),topic,'建议处理 · '+ex.recommendation);
  if (ex.warning) linkedText(add(box,'p','','warn'),topic,ex.warning);
  const amount=(value,unit='CKB')=>value || value===0 ? value+' '+unit : '';
  const amounts=[
    ['资助',amount(ex.grant_usd,'USD'),amount(ex.grant_ckb)],
    ['已付',amount(ex.paid_ckb)],
    ['已批未付',amount(ex.reserved_ckb)]
  ].filter(([,a,b])=>a||b);
  const dates=[ex.start_date && '起始 '+ex.start_date,ex.start_basis].filter(Boolean);
  const legacyDates=[ex.last_update && '上次更新 '+ex.last_update,ex.due_date && '应更新 '+ex.due_date].filter(Boolean);
  const {funds,materials,originals,notes}=TalkBrief.evidenceSections(ex,topic);
  let detail;
  const hasFacts=funds.length || materials.length || originals.length || notes.length || dates.length || amounts.length;
  if (hasFacts || legacyDates.length) {
    detail=fold(box,'查看依据与资金');
    const section=(key,title)=>{
      const block=add(detail,'section');
      block.dataset.evidenceSection=key;
      add(block,'h2',title);
      return block;
    };
    if (funds.length || amounts.length) {
      const block=section('funds','资金与批准依据');
      if (amounts.length && parent===main && state.user.tasks) add(block,'small','本轮决议前的资金口径');
      for (const [label,...values] of amounts) {
        const row=add(block,'div','','fund-row');
        add(row,'span',label,'meta');
        add(row,'span',values.filter(Boolean).join(' · '));
      }
      const check=TalkBrief.receiptCheck(ex,funds);
      if (check) add(block,'div',check,'meta');
      briefRows(block,topic,funds);
    }
    if (materials.length) briefRows(section('materials','申请人提交材料'),topic,materials);
    if (originals.length || notes.length) {
      const block=section('originals','原提案与跟进要求');
      briefRows(block,topic,originals);
      briefRows(block,topic,notes);
    }
    if (dates.length) linkedText(add(detail,'p','','meta'),topic,dates.join(' · '));
  }
  function appendLegacyDates() {
    if (!legacyDates.length) return;
    linkedText(add(detail,'p','','meta legacy-timing'),topic,legacyDates.join(' · '));
  }
  if (showAgreement) {
    let previous='';
    function render(value) {
      const visible=!!value && typeof value==='object' && !Array.isArray(value) && !!value.status;
      const key=visible?JSON.stringify(value):'absent';
      if (previous===key) return;
      previous=key;
      const old=box.querySelector('.update-agreement');
      const expanded=old?.querySelector('details')?.open;
      old?.remove();
      detail?.querySelector('.legacy-timing')?.remove();
      if (detail) detail.hidden=visible && !hasFacts;
      if (visible) {
        const slot=add(box,'section','','update-agreement');
        if (detail) detail.before(slot);
        agreementCard(slot,topic,value);
        if (expanded) slot.querySelector('details').open=true;
      } else appendLegacyDates();
    }
    agreementViews.set(box,{topic:String(topic),render});
    render(ex.update_agreement);
  } else appendLegacyDates();
}
// The preview and the real form use identical server choices. Without a
// voter callback, all state stays in this element and never enters the editor.
function ballotControls(parent,{primary,options,execution,countedAs,choice='',amount='',basis='',onVote}) {
  const practice=!onVote;
  const row=add(parent,'div','',execution?'execution-votes':'row split');
  const base=()=>primary.find(k=>k===choice || options[k]?.choice===choice);
  const buttons=primary.map(k=>{
    const select=()=>{
      choice=base()===k?'':k;
      if (budget) {
        budget.value='';
        budget.partial?.reset(choice==='部分通过并结项');
      }
      draw(true);
    };
    if (!practice) return button(row,k,select);
    const control=add(row,'button',k);
    control.type='button';
    control.onclick=select;
    return control;
  });
  let budget;
  if (execution) {
    const funding=add(parent,'label',practice?'模拟拨款建议（按立项总额，可选）':'建议拨款（按立项总额，可选）','vote-budget');
    budget=add(funding,'input');
    budget.name=practice?'preview_budget':'suggested_budget';
    budget.type='text';
    budget.autocomplete='off';
    budget.placeholder='例如 40% 或 400 USD';
    budget.value=choice ? amount : '';
    if(execution.partial_settlement&&globalThis.PartialSettlement){
      budget.partial=PartialSettlement.editor(budget,()=>execution,{vote:true,changed:()=>draw(true)});
      budget.partial.reset(choice==='部分通过并结项',basis||(amount?'legacy':'total'));
    }
    budget.oninput=()=>draw(true);
  }
  const second=add(parent,'div','','row');
  second.id=practice?'practiceHint':'preview';
  const label=add(second,'label');
  const lean=add(label,'input');
  lean.type='checkbox';
  const supplement=add(label,'span');
  const hint=add(second,'strong','','accent');
  hint.setAttribute('aria-live','polite');
  lean.onchange=()=>{
    const k=base();
    choice=lean.checked?options[k].choice:k;
    draw(true);
  };
  let simulate;
  if (practice) {
    // Deliberately avoid task(), status(), the meeting heartbeat and all API calls.
    simulate=add(parent,'button','模拟提交评审');
    simulate.type='button';
    simulate.onclick=()=>{
      const value=budget && !budget.parentElement.hidden ? budget.value.trim() : '';
      if (value && !PanelHost.validFunding(value)) {
        hint.textContent='请填写正数美元金额或不超过 100% 的正比例，最多两位小数。';
        return;
      }
      const proposal=budget?.partial?.proposal();
      if(proposal?.error){hint.textContent=proposal.error;return}
      const label=proposal?.budget_basis?PartialSettlement.label({decision:choice,budget:value,...proposal}):value;
      hint.textContent=['模拟完成',choice,label,'未发送，不计票'].filter(Boolean).join(' · ');
    };
  }
  function draw(changed=false) {
    const k=base(), opt=options[k];
    buttons.forEach(b=>b.setAttribute('aria-pressed', String(b.textContent===k)));
    if (budget) {
      budget.parentElement.hidden=!PanelHost.portion(choice);
      if (budget.parentElement.hidden) budget.value='';
    }
    lean.parentElement.hidden=!opt;
    lean.checked=!!opt && choice===opt.choice;
    supplement.textContent=opt?.label||'';
    if (practice) {
      simulate.disabled=!choice;
      hint.textContent=choice?'模拟票向 · '+countedAs(choice):'';
    } else {
      hint.textContent=choice?(k?'':'旧记录 · '+choice+'　')+'本票计为'+countedAs(choice):'仅留言不计票';
      if (changed) onVote(choice);
    }
  }
  draw();
  return budget;
}
async function openProject(p,meeting=null) {
  const week=meeting?.week || p.review_week || state.user.week, topic=p.topic_id;
  if (!meeting && awaitingRound(p)) {
    if (state.editor) await PanelVoice.detach();
    state.editor=null;
    page('project',topic,topic);
    title(p,labels[p.bucket]);
    agendaNote(main,p);
    button(main,'更新已知项目的跟帖',async()=>{
      status('正在同步本周上会项目…');
      const result=await api('meeting-items/refresh',{});
      if (result.status==='busy') return status('已有任务运行中，请稍后重载。');
      await refresh();
      status(result.message||'',result.status==='partial'||result.status==='failed');
    });
    return;
  }
  const data=await api('meeting-items/opinions?'+new URLSearchParams({week,topic_id:topic}));
  if (data.username!==state.user.member || data.bucket!==p.bucket || data.number!==p.number)
    throw Error('身份或评审轮次已变，请刷新。');
  const context=p.bucket==='in_progress' && (meeting?.current.execution || data.execution || p.execution);
  const execution=context && !context.legacy ? context : null;
  if (execution && data.execution && execution.scene!==data.execution.scene)
    throw Error('评审事项已变化，请刷新核对。');
  if (state.editor) await PanelVoice.detach();
  state.editor=null;
  page('project',topic,topic);
  const followup=!meeting && !data.closed && !data.archived && needsFollowup(p);
  title(p,labels[p.bucket]+' · 第 '+data.number+' 轮'+(followup?' · '+followupLabel(p):''));
  if (!data.closed && !data.archived) agendaNote(main,p);
  if (data.warning||data.change) linkedText(add(main,'p','','warn'),topic,data.warning||data.change);
  if (context) {
    const edit=!meeting && !p.closed && !data.closed && !p.archived && !data.archived &&
      data.execution && data.scene_edit;
    executionSummary(context,meeting,topic,main,!p.archived && !data.archived,edit && {
      blocked:edit.blocked,
      switchScene:edit.token && (scene=>switchAsyncScene(topic,week,data,scene))
    });
  }
  applicantBrief(main,p,p.summary,data.archived ? null : context);
  const drafts=meeting ? [] : state.drafts.filter(d=>String(d.topic_id)===topic);
  for (const draft of drafts) button(main,'审阅 '+draft.reply_week+' · '+reply(draft)+' →',async()=>{
    await openDraft(draft.id);
  },'flat link');
  if (data.items.length && !meeting) {
    const counts=Object.entries(data.votes).map(([k,v])=>k+' '+v+' 票').join(' · ');
    opinions(fold(main,'本轮意见 · '+(counts||data.items.length+' 条')+(data.majority?' ｜ 多数 '+data.majority:'')),data.items);
  }
  if (meeting) {
    const box=fold(main,'本轮意见');
    box.id='roomOpinions';
    PanelMeeting.opinions(meeting);
  }
  if (data.closed) {add(main,'h2','本轮已发布');return}
  if (p.archived || data.archived) {add(main,'h2','历史记录 · 只读');return}
  const rules=data.ballot_rules || {};
  const primary=execution ? PanelHost.sceneChoices(execution,rules) : rules.primary || [];
  if (!primary.length) {
    add(main,'p','请刷新或更新侧栏后重新核对评审事项。','warn');
    if (data.can_vote) return;
  }
  const options=execution ? {} : rules.options || {};
  const countedAs=choice=>execution ? choice : rules.counted_as?.[choice] || choice;
  let own=data.items.find(item=>item.username===data.username);
  let choice=data.can_vote ? own?.decision||'' : '';
  if (execution && choice && (!primary.includes(choice) || own.review_scene!==execution.scene)) {
    add(main,'p','此前的表态与当前评审事项不同，请重新选择。','warn');
    choice='';
  }
  const controls={primary,options,execution,countedAs};
  let budget;
  const amount=()=>budget && !budget.parentElement.hidden ? budget.value.trim() : '';
  if (data.can_vote) {
    add(main,'h2','我的表态');
    budget=ballotControls(main,{...controls,choice,amount:own?.budget||'',basis:own?.budget_basis||'',onVote:value=>{choice=value;update();}});
  } else if (primary.length && data.can_vote===false && liaison()) {
    const box=add(main,'section','','box practice');
    box.setAttribute('aria-label','委员评审预览');
    add(box,'h2','委员评审 · 仅预览，不计票');
    add(box,'p','选择和模拟金额仅在本页显示。下方留言可单独发送。','meta');
    ballotControls(box,controls);
  }
  add(main,'h2',data.can_vote?'我的具体意见':'联络员留言');
  const note=add(main,'textarea');
  note.rows=5;
  note.maxLength=4000;
  note.placeholder='记录理由、具体问题或建议';
  note.value=own?.note||'';
  note.oninput=update;
  state.editor={topic,week,number:data.number,note,title:p.title,choice:()=>[choice,amount()].filter(Boolean).join(' · ')};
  PanelVoice.attach({editor:note, member:data.username, week, topic, number:data.number,
    onUnwritten:text=>PanelMeeting.preserve(topic,p.title,data.number,text),
    sessionId:meeting?.session_id || '', onBusy:()=>{header();PanelMeeting.busyChanged()}});

  actions.hidden=false;
  const save=button(actions,'',async()=>{
    if (PanelVoice.busy() || PanelVoice.listening()) {
      const before=note.value;
      await PanelVoice.stop({follow:!!meeting});
      if (before!==note.value || PanelVoice.busy())
        return status('请核对最后的语音输入后再提交。');
    }
    if (amount() && !PanelHost.validFunding(amount())) {
      return status('请填写正数美元金额或不超过 100% 的正比例，最多两位小数。',true);
    }
    if (own?.decision && !choice && !await ask('改为仅留言？','这会撤回你的本轮表决。')) return;
    const live=await freshPanel();
    const current=live.projects.find(item=>item.topic_id===topic);
    if (live.csrf_token!==state.user.csrf_token || live.member!==data.username) {
      login();
      throw Error('登录身份已变化，请重新连接。');
    }
    if ((!meeting&&(current?.review_week||live.week)!==week) || (!meeting&&!current) || (current&&(current.closed || current.bucket!==p.bucket || current.number!==data.number)))
      throw Error('项目周次、状态或评审轮次已变化。请复制未提交意见，再刷新核对。');
    const body={week,topic_id:topic,number:data.number,decision:choice,note:note.value};
    if(data.material)body.material=data.material;
    if (execution) {
      if (current?.execution && current.execution.scene!==execution.scene)
        throw Error('评审事项已变化，请复制未提交的意见后刷新。');
      body.review_scene=execution.scene;
      if (data.can_vote) {
        body.budget=amount();
        const proposal=budget?.partial?.proposal();
        if(proposal?.error)return status(proposal.error,true);
        if(proposal?.budget_basis)body.budget_basis=proposal.budget_basis;
      }
    }
    if (meeting) body.meeting=await PanelMeeting.beforeVote(meeting,own);
    let result;
    try { result=await api('meeting-items/opinions',body); }
    catch (error) {
      if (meeting || error.status!==409) throw error;
      recover=button(actions,'保留输入并载入新版',loadLatest);
      save.disabled=true;
      return status(error.message+' 当前输入已保留。',true);
    }
    if (meeting) {
      state.dirty=false;
      own=result.items.find(item=>item.username===data.username);
      if (own) {
        note.value=own.note || '';
        if (budget) {
          budget.value=own.budget || '';
          budget.partial?.reset(choice==='部分通过并结项',own.budget_basis||(own.budget?'legacy':'total'));
        }
      }
      update();
      PanelMeeting.afterVote();
      return status('已提交 · '+p.title+(choice?' · 计入'+countedAs(choice):' · 仅留言'));
    }
    await PanelVoice.detach();
    state.editor=null;
    page('list');
    try { await refresh(false); }
    catch (err) {
      if (err.signedOut) login();
      return status('已提交，但列表刷新失败。请刷新核对，勿重复提交。',true);
    }
    status('已提交 · '+p.title+(choice?' · 计入'+countedAs(choice):' · 仅留言'));
  },'primary');
  // Keep the rejected text in this signed-in sidebar only. Never retry a stale
  // vote with a freshly fetched revision, even when the user edited only the note.
  let recover,backup;
  async function loadLatest() {
    if (PanelVoice.busy() || PanelVoice.listening()) return status('请先结束语音输入并核对转写。');
    const funding=globalThis.PartialSettlement?.label({decision:choice,budget:amount(),
      budget_basis:budget?.partial?.basis()}) || amount();
    const text=[week+' 起',choice||'仅留言',funding].filter(Boolean).join(' · ')+'\n'+note.value;
    if (text!==backup) {
      PanelMeeting.preserve(topic,p.title,data.number,text);
      backup=text;
    }
    await refresh();
    if (state.user?.member===data.username) status('已载入新版。可展开「已保留未提交意见」对照，核对后再提交。');
  }
  function update() {
    const savedBasis=own?.decision==='部分通过并结项'&&own?.budget?own.budget_basis||'legacy':'';
    const basisChanged=!!budget?.partial&&budget.partial.basis()!==savedBasis;
    save.disabled=!!recover || (!choice&&!note.value.trim()) || (!!meeting && own && !own.origin_week && !basisChanged &&
      choice===(own.decision||'') && amount()===(own.budget||'') && note.value===(own.note||''));
    save.textContent=save.disabled && meeting && own && !own.origin_week && (choice||note.value.trim()) ?
      '已提交 · 可继续修改' : choice?'提交第 '+data.number+' 轮评审':own?.decision?'改为仅留言':'提交留言';
    markDirty(basisChanged || choice!==(own?.decision||'') || amount()!==(own?.budget||'') || note.value!==(own?.note||''));
  }
  update();
}

function workbenchTab(tab,owner) {
  if (!Number.isInteger(tab?.id) || !!tab.incognito!==!!owner.incognito) return null;
  try {
    const pending=tab.pendingUrl ? new URL(tab.pendingUrl) : null;
    // Chrome may not have committed the first navigation after tabs.create.
    const page=tab.url && tab.url!=='about:blank' ? new URL(tab.url) : pending;
    if (!page) return null;
    for (const url of [page,pending]) {
      if (url && (url.origin!==BASE || url.username || url.password ||
          !['/','/static/index.html'].includes(url.pathname))) return null;
    }
    const authorizing=[page,pending].some(url=>url && /(?:^#|&)(?:access_code|ai_authorize)=/.test(url.hash));
    return {page,pending,authorizing};
  } catch { return null; }
}

async function openDraft(id) {
  if (!Number.isSafeInteger(id) || !/^[1-9]\d{0,14}$/.test(id)) throw Error('草稿编号无效');
  const opened=await focusDraftTab('#review-draft-'+id);
  if (!opened) status('工作台暂不能切换，已保留原页面。请先保存或完成当前操作，再点击待审稿。',true);
  else if (!state.user.build_version) status('旧版工作台请手动进入「审阅队列」。');
}

async function focusDraftTab(fragment) {
  if (!/^#review-draft-[1-9]\d{0,14}$/.test(fragment)) throw Error('草稿编号无效');
  const draftId=Number(fragment.slice('#review-draft-'.length));
  const owner=await chrome.windows.getCurrent();
  const find=async()=> (await chrome.tabs.query({windowType:'normal'})).filter(t=>workbenchTab(t,owner));
  const rank=tab=>2*Number(tab.windowId===owner.id)+Number(!!tab.active);
  const tabs=await find();
  tabs.sort((a,b)=>rank(b)-rank(a) || (b.lastAccessed||0)-(a.lastAccessed||0));
  async function focus(tab){
    await chrome.tabs.update(tab.id,{active:true});
    if(tab.windowId!==owner.id) await chrome.windows.update(tab.windowId,{focused:true});
  }
  let held;
  for (const tab of tabs) {
    const before=workbenchTab(tab,owner);
    if(before.authorizing||before.pending||tab.status==='loading'){
      held??=tab;
      if(before.pending?.hash===fragment){await focus(tab);return true}
      continue;
    }
    const response=await chrome.tabs.sendMessage(tab.id,{type:'open-pending-draft',workbenchOrigin:BASE,draftId},{frameId:0})
      .catch(()=>null);
    const current=await chrome.tabs.get(tab.id).catch(()=>null);
    const after=workbenchTab(current,owner);
    if (!after) continue;
    // No bridge, a legacy page, a timeout or an edit all mean "do not navigate".
    if(response?.accepted!==true||response.blocked||after.pending||after.authorizing){
      held??=current;
      continue;
    }
    await focus(current);
    return true;
  }
  const remaining=await find();
  const existing=remaining.find(t=>t.id===held?.id)||remaining[0];
  if(existing){await focus(existing);return false}
  await chrome.tabs.create({windowId:owner.id,url:BASE+'/'+fragment,active:true});
  return true;
}

async function refresh(resume=true) {
  await load();
  const active=project(state.talk?.topicId);
  await PanelMeeting.discover();
  if (resume && state.view==='project' && project(state.topic)) return openProject(project(state.topic));
  if (resume && state.follow && active) return openProject(active);
  list();
}
let tabRead=0;
async function readTalk() {
  const reading=++tabRead;
  if (state.busy) { state.pendingFollow=true; return; }
  const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
  if (state.busy) { state.pendingFollow=true; return; }
  if (reading!==tabRead) return;
  const prev=state.talk;
  state.talk=parseTalkLocation(tab?.url);
  header();
  if(PanelProposal.visible() || !state.user || state.talk?.topicId===prev?.topicId || PanelMeeting.switching()) return;
  if(PanelMeeting.joined()) return;
  if(state.dirty||PanelVoice.listening()||PanelVoice.busy()) {
    if(state.talk && state.topic!==state.talk.topicId) status('已锁定当前内容，不会切换提交对象。');
    return;
  }
  const active=project(state.talk?.topicId);
  if(state.follow && active) task(()=>openProject(active));
  else if(state.view==='list'||(state.follow && state.talk)) list();
}
$('home').onclick=()=>task(async()=>{
  if (!await canLeave()) return;
  if(state.user) await refresh(false);
  else await refresh();
});
$('reload').onclick=()=>task(async()=>{
  if(PanelMeeting.joined())return PanelMeeting.refresh();
  if(state.dirty||PanelVoice.listening()||PanelVoice.busy())
    return status('已保留当前输入，请先完成语音或提交意见再重载。');
  if(await canLeave()) await refresh();
});
$('follow').onclick=()=>task(async()=>{
  state.follow=!state.follow;
  header();
  const active=project(state.talk?.topicId);
  if(state.follow && active) await openProject(active);
});
$('logout').onclick=()=>task(async()=>{
  if(!await ask('退出钱包登录？','此浏览器中 '+new URL(BASE).hostname+' 的工作台也将退出，未提交内容会丢失。其他入口保持原登录状态。')) return;
  // The server requires the workbench HTTPS Origin for logout, including when the last
  // web tab is closed. Use one new, inactive tab. Never close a user's existing tab.
  await PanelVoice.detach();
  const tab=await chrome.tabs.create({url:BASE+'/', active:false});
  try {
    const deadline=Date.now()+15000;
    let ready=false;
    while(Date.now()<deadline && !ready) {
      await new Promise(resolve=>setTimeout(resolve,150));
      const info=await chrome.tabs.get(tab.id);
      if((info.pendingUrl && info.pendingUrl!==BASE+'/') ||
          (info.url && info.url!=='about:blank' && info.url!==BASE+'/')) break;
      if(info.status!=='complete' || info.pendingUrl || info.url!==BASE+'/') continue;
      const ack=await chrome.tabs.sendMessage(tab.id,{type:'check-logout',workbenchOrigin:BASE}, {frameId:0}).catch(()=>null);
      ready=ack?.ok===true;
    }
    if(!ready) throw Error('工作台无法连接，请在工作台页面退出。');
    const confirmed=await chrome.tabs.get(tab.id);
    if(confirmed.url!==BASE+'/' || confirmed.pendingUrl || confirmed.status!=='complete')
      throw Error('工作台页面已切换，退出操作已停止。');
    const result=await chrome.tabs.sendMessage(tab.id,
      {type:'wallet-logout',workbenchOrigin:BASE,csrf:state.user.csrf_token},{frameId:0});
    if(!result?.ok) throw Error('退出未完成，请刷新核对登录账号。');
  } finally {
    const info=await chrome.tabs.get(tab.id).catch(()=>null);
    if(info && !info.active && !info.pendingUrl && info.url===BASE+'/') await chrome.tabs.remove(tab.id).catch(()=>{});
  }
  login();
});
PanelProposal.setup();
PanelMeeting.setup();
header();
chrome.tabs.onActivated.addListener(readTalk);
chrome.tabs.onUpdated.addListener((id,change,tab)=>{
  if(tab.active && (change.url || change.status==='complete')) readTalk();
});
window.addEventListener('focus',()=>{
  if(!state.user && !state.busy) task(()=>refresh());
});
// Clear the view when the wallet session expires or the browser switches accounts.
setInterval(()=>{
  if(!state.user || state.busy || document.hidden || PanelMeeting.joined()) return;
  const token=state.user.csrf_token;
  api('review-panel').then(user=>{
    if(!state.busy && state.user?.csrf_token===token && user.csrf_token!==token) login();
  }).catch(err=>{
    if(err.signedOut && !state.busy && state.user?.csrf_token===token) login();
  });
},60000);
task(async()=>{
  await chooseInitialSite();
  const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
  state.talk=parseTalkLocation(tab?.url);
  await refresh();
});
