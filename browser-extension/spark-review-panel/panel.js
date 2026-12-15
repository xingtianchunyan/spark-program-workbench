'use strict';

const BASE = 'https://spark-workbench-pilot-production.up.railway.app';
const $ = id => document.getElementById(id);
const main = $('main'), actions = $('actions');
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
  if (state.busy) return;
  state.busy = true;
  for (const el of [main, actions, $('home'), $('reload'), $('follow'), $('logout')]) el.inert = true;
  status();
  try {
    await fn();
  } catch (e) {
    if (e.signedOut) login();
    status(e.message, true);
  } finally {
    for (const el of [main, actions, $('home'), $('reload'), $('follow'), $('logout')]) el.inert = false;
    state.busy = false;
    if (state.pendingFollow) {
      state.pendingFollow = false;
      readTalk();
    }
  }
}

// Business requests originate here. Logout is sent from a dedicated same-origin workbench tab.
const readable = new Set(['review-panel','drafts','drafts/item','meeting-items/opinions']);
const writable = new Set(['meeting-items/opinions','drafts/approve','drafts/reviewed',
                          'drafts/comment']);
async function api(path, body) {
  if (!(body ? writable : readable).has(path.split('?')[0])) throw Error('未支持的操作');
  const options = {credentials:'include', cache:'no-store', redirect:'error', signal:AbortSignal.timeout(20000)};
  if (body) {
    options.method = 'POST';
    options.body = JSON.stringify(body);
    options.headers = {'Content-Type':'application/json', 'X-CSRF-Token':state.user.csrf_token};
  }
  const res = await fetch(BASE + '/api/' + path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = Error(data.error || '工作台请求失败，请刷新核对 · ' + res.status);
    err.signedOut = res.status === 401 || (res.status === 403 && /CSRF/.test(err.message));
    throw err;
  }
  return data;
}
function header() {
  const user = state.user;
  $('member').hidden = !user;
  $('follow').hidden = !user;
  $('home').textContent = !user ? 'Spark 委员会' : state.view === 'list' ? '我的待办' : '‹ 我的待办';
  $('who').textContent = user ? user.member + (user.can_vote ? '' : ' · 联络员') : '';
  const lock = state.dirty || state.view === 'draft';
  $('follow').textContent = lock ? '已锁定' : state.follow ? '跟随 Talk' : '已暂停跟随';
  $('follow').disabled = lock;
  $('follow').setAttribute('aria-pressed', String(state.follow && !lock));
  const talk = state.talk;
  $('place').textContent = user && talk && talk.topicId === state.topic ? '当前第 ' + talk.floor + ' 楼' :
    state.dirty ? '尚未提交' : user ? user.week + ' 起' : '';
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
  state.user = null;
  state.drafts = [];
  page('login');
  add(main,'h1','连接委员会工作台');
  add(main,'p','请在工作台窗口中用已绑定的钱包签名。完成后可关闭窗口，直接在论坛旁评审。');
  button(main,'打开钱包登录',async () => {
    await chrome.windows.create({url:BASE+'/', type:'popup', width:660, height:800});
    status('登录后点击刷新，或返回此侧栏。');
  },'primary');
  add(main,'p','侧栏使用当前 Chrome 的登录会话。若已登录仍无法连接，请确认使用同一浏览器配置并允许扩展访问工作台。','meta');
}
async function canLeave() {
  return !state.dirty || await ask('放弃本次编辑？','尚未提交的内容会丢失。');
}
async function load() {
  const user = await api('review-panel');
  if (!user.member || !user.csrf_token || !Array.isArray(user.projects)) throw Error('工作台需要更新到 2.22.0 或以上');
  if (state.user && state.user.csrf_token !== user.csrf_token) login();
  const {drafts} = await api('drafts?status=pending');
  state.user = user;
  state.drafts = drafts;
}
const project = topic => state.user.projects.find(p=>p.topic_id===topic);
const needsVote = p => state.user.can_vote && !p.closed && (!p.voted || (p.warning && p.inherited));
const reply = d => '回复 #' + (d.reply_number || d.id);
function list() {
  page('list');
  const cards = state.user.projects;
  const due = cards.filter(needsVote);
  const nav = add(main,'nav');
  for (const [value,title] of [['todo','待办 '+(due.length+state.drafts.length)],['all','全部项目'],['done','已处理']]) {
    const tab = button(nav,title,()=>{state.filter=value;list()},'flat');
    tab.setAttribute('aria-pressed', String(value===state.filter));
  }
  const items = state.filter==='todo' ? due : state.filter==='all' ? cards :
    cards.filter(p=>p.closed || (p.voted && !needsVote(p)));
  function card(topic,title,detail,open) {
    const current = topic===state.talk?.topicId;
    const el = button(main,title,open,'card'+(current?' current':''));
    add(el,'small',(current?'当前帖子 · ':'') + detail);
  }
  if (items.length) {
    add(main,'h2',(state.filter==='todo'?'待表决':'本周项目')+' · '+items.length);
    for (const p of items) card(p.topic_id,p.title,
      [labels[p.bucket], '第 '+p.number+' 轮', p.closed?'已发布':p.warning||(
       p.voted?'已表决':p.floor?'申请人 #'+p.floor:'')].filter(Boolean).join(' · '),()=>openProject(p));
  }
  if (state.filter==='todo' && state.drafts.length) {
    add(main,'h2','待审稿 · '+state.drafts.length);
    for (const d of state.drafts) card(String(d.topic_id),d.title,
      [d.reply_week,reply(d),d.my_approval?'已同意，待完成':'待审阅'].join(' · '),()=>openDraft(d.id));
  }
  if (!items.length && (state.filter!=='todo'||!state.drafts.length)) {
    add(main,'h2',state.filter==='todo'?'暂时没有待办':'暂无项目');
    if (state.filter==='todo') add(main,'p','从「全部项目」查看本周进展和委员意见。','meta');
  }
  const active = project(state.talk?.topicId);
  if (active) {
    actions.hidden=false;
    button(actions,'继续当前帖子 →',()=>openProject(active),'primary');
  }
}
function title(p, caption) {
  add(main,'h1',p.title || '#'+p.topic_id);
  const row=add(main,'div','','row meta');
  add(row,'span',caption);
  const topic = String(p.topic_id);
  if (/^[1-9]\d{0,14}$/.test(topic)) {
    const floor = Number.isSafeInteger(p.floor) && p.floor>0 ? '/'+p.floor : '';
    button(row,'定位原帖 ↗',()=>chrome.tabs.create({url:'https://talk.nervos.org/t/'+topic+floor}),'flat link');
  }
}
function opinions(parent,items) {
  for (const v of items) {
    const box=add(parent,'div','','box');
    add(box,'strong',[v.username,v.decision||'留言',v.counted_as?'计入'+v.counted_as:'',v.origin_week?'沿用 '+v.origin_week:''].filter(Boolean).join(' · '));
    if(v.note) add(box,'p',v.note);
  }
}
function markDirty(value=true) {
  state.dirty=value;
  header();
}
async function openProject(p) {
  const week=state.user.week, topic=p.topic_id;
  const data=await api('meeting-items/opinions?'+new URLSearchParams({week,topic_id:topic}));
  if (data.username!==state.user.member || data.bucket!==p.bucket || data.number!==p.number)
    throw Error('身份或评审轮次已变，请刷新。');
  page('project',topic,topic);
  title(p,labels[p.bucket]+' · 第 '+data.number+' 轮');
  if (data.warning||data.change) add(main,'p',data.warning||data.change,'warn');
  if (p.summary||p.update) {
    const box=add(main,'div','','box');
    if (p.summary) add(box,'p',p.summary);
    if (p.update) add(fold(box,'申请人更新'+(p.floor?' · #'+p.floor:'')),'p',p.update);
  }
  const drafts=state.drafts.filter(d=>String(d.topic_id)===topic);
  for (const draft of drafts) button(main,'审阅 '+draft.reply_week+' · '+reply(draft)+' →',async()=>{
    if(await canLeave()) await openDraft(draft.id);
  },'flat link');
  if (data.items.length) {
    const counts=Object.entries(data.votes).map(([k,v])=>k+' '+v+' 票').join(' · ');
    opinions(fold(main,'本轮意见 · '+(counts||data.items.length+' 条')+(data.majority?' ｜ 多数 '+data.majority:'')),data.items);
  }
  if (data.closed) {add(main,'h2','本轮已发布');return}
  const {primary,options,counted_as}=data.ballot_rules;
  const own=data.items.find(item=>item.username===data.username);
  let choice=data.can_vote ? own?.decision||'' : '';
  const getBase=()=>primary.find(k=>k===choice || options[k]?.choice===choice);
  const buttons=[];
  let lean, supplement, preview;
  if (data.can_vote) {
    add(main,'h2','我的表态');
    const row=add(main,'div','','row split');
    for (const k of primary) buttons.push(button(row,k,()=>{
      choice=getBase()===k?'':k;
      update();
    }));
    const second=add(main,'div','','row');
    second.id='preview';
    const label=add(second,'label');
    lean=add(label,'input');
    lean.type='checkbox';
    supplement=add(label,'span');
    preview=add(second,'strong','','accent');
    preview.setAttribute('aria-live','polite');
    lean.onchange=()=>{
      const k=getBase();
      choice=lean.checked?options[k].choice:k;
      update();
    };
  }
  add(main,'h2',data.can_vote?'我的具体意见':'联络员留言');
  const note=add(main,'textarea');
  note.rows=5;
  note.maxLength=4000;
  note.placeholder='记录理由、具体问题或建议';
  note.value=own?.note||'';
  note.oninput=update;
  actions.hidden=false;
  const save=button(actions,'',async()=>{
    if (own?.decision && !choice && !await ask('改为仅留言？','这会撤回你的本轮表决。')) return;
    const live=await api('review-panel');
    const current=live.projects.find(item=>item.topic_id===topic);
    if (live.csrf_token!==state.user.csrf_token || live.member!==data.username) {
      login();
      throw Error('登录身份已变化，请重新连接。');
    }
    if (live.week!==week || !current || current.closed || current.bucket!==p.bucket || current.number!==data.number)
      throw Error('项目周次、状态或评审轮次已变化。请复制未提交意见，再刷新核对。');
    await api('meeting-items/opinions',{week,topic_id:topic,number:data.number,decision:choice,note:note.value});
    page('list');
    try { await refresh(false); }
    catch (err) {
      if (err.signedOut) login();
      return status('已提交，但列表刷新失败。请刷新核对，勿重复提交。',true);
    }
    status('已提交 · '+p.title+(choice?' · 计入'+counted_as[choice]:' · 仅留言'));
  },'primary');
  function update() {
    if(data.can_vote) {
      const base=getBase(), opt=options[base];
      buttons.forEach(b=>b.setAttribute('aria-pressed', String(b.textContent===base)));
      lean.parentElement.hidden=!opt;
      lean.checked=!!opt && choice===opt.choice;
      supplement.textContent=opt?.label||'';
      preview.textContent=choice?(base?'':'旧记录 · '+choice+'　')+'本票计为'+counted_as[choice]:'仅留言不计票';
    }
    save.disabled=!choice&&!note.value.trim();
    save.textContent=choice?'提交第 '+data.number+' 轮评审':own?.decision?'改为仅留言':'提交留言';
    markDirty(choice!==(own?.decision||'') || note.value!==(own?.note||''));
  }
  update();
}

function showComments(parent,comments) {
  for(const c of comments.filter(c=>!c.deleted_at)) {
    const item=add(parent,'div','','box');
    add(item,'small',c.author+' · '+(c.disposition||'未处理'));
    add(item,'p',c.quote,'quote');
    add(item,'p',c.body);
  }
}
async function openDraft(id) {
  const d=await api('drafts/item?id='+encodeURIComponent(id)+'&proposal=0');
  if (d.viewer_status!=='pending') {
    await refresh(false);
    status('此稿已移出你的待审阅队列。');
    return;
  }
  page('draft',id,String(d.topic_id));
  title(d,[d.reply_week,reply(d),'V'+d.round_number].join(' · '));
  for (const text of [...(d.record_alerts||[]),...(d.record_notices||[])]) add(main,'p',text,'warn');
  const context=d.basis?.draft_context||{};
  const source=d.basis?.committee_opinions || context.committee_opinions;
  const result=d.basis?.resolution?.decision || context.draft_situation?.conclusion?.label ||
    (context.committee_opinions?.formal_review ? context.committee_opinions.decision : '');
  if (result) add(main,'strong','起草时结论 · '+result,'accent');
  if (d.basis?.resolution?.note) add(main,'p',d.basis.resolution.note);
  if(source?.items?.length) opinions(fold(main,'起草时委员意见'),source.items);
  if (d.history.length) {
    const previous=fold(main,'查看上轮变更和批注');
    const last=d.history.at(-1);
    add(previous,'p',last.diff || '正文无差异','meta');
    showComments(previous,last.comments||[]);
  }
  add(main,'h2','回复正文');
  const copy=add(main,'textarea');
  copy.id='copy';
  copy.rows=12;
  copy.readOnly=true;
  copy.value=d.draft_content;
  copy.setAttribute('aria-label','回复正文');
  const compose=add(main,'div');
  const quote=add(compose,'p','','quote');
  const body=add(compose,'textarea');
  body.placeholder='填写对选中段落的批注';
  body.rows=3;
  compose.hidden=true;
  let range=null;
  const identity={id:d.id,revision:d.revision};
  const comments=d.comments.filter(c=>!c.deleted_at);
  const open=comments.filter(c=>!['已采纳','不采纳'].includes(c.disposition)).length;
  function annotate(start,end) {
    if (start===end) return status('请先在回复正文中选中一段文字。',true);
    // DOM offsets use UTF-16. The workbench counts Unicode code points.
    const chars=Array.from(copy.value);
    range={start,end};
    quote.textContent=chars.slice(start,end).join('');
    compose.hidden=false;
    markDirty();
    body.focus();
  }
  button(compose,'保存批注',async()=>{
    if(!body.value.trim()) return status('请填写批注内容。',true);
    if(d.my_approval && !await ask('添加批注并撤回同意？','保存后仍保留在待审阅列表。')) return;
    await api('drafts/comment',{...identity,...range,body:body.value,withdraw:!!d.my_approval});
    markDirty(false);
    await openDraft(id);
    status('已保存批注'+(d.my_approval?'，已撤回同意':''));
  },'primary');
  button(compose,'取消',()=>{
    body.value='';
    compose.hidden=true;
    markDirty(false);
  },'flat');
  button(main,'＋ 对选中文字添加批注',()=>{
    if(!compose.hidden) return status('请先保存或取消正在编辑的批注。');
    const count=i=>Array.from(copy.value.slice(0,i)).length;
    annotate(count(copy.selectionStart),count(copy.selectionEnd));
  },'flat link');
  if(comments.length) add(main,'h2','本轮批注 · '+comments.length);
  for(const c of comments) {
    showComments(main,[c]);
    if(Number.isInteger(c.start_offset)&&Number.isInteger(c.end_offset)) {
      button(main,'对同段另加批注',()=>{
        if(!compose.hidden) return status('请先保存或取消正在编辑的批注。');
        if(Array.from(copy.value).slice(c.start_offset,c.end_offset).join('')!==c.quote)
          return status('原段落已变化，请重新选择。',true);
        annotate(c.start_offset,c.end_offset);
      },'flat');
    }
  }
  actions.hidden=false;
  const label=add(actions,'label');
  const agree=add(label,'input');
  agree.type='checkbox';
  agree.checked=Boolean(d.my_approval);
  add(label,'strong','同意草稿');
  add(label,'small','仅对 V'+d.round_number+' 表态','space');
  agree.onchange=()=>{
    const approved=agree.checked;
    agree.checked=!!d.my_approval;
    task(async()=>{
      if(state.dirty) return status('请先保存或取消正在编辑的批注。',true);
      const alerts=[open?'有 '+open+' 条未处理批注。':'',...(d.record_alerts||[]),
                    d.modified?'本轮正文有修改。':'','本次只记录表态，审阅进度不变。'];
      if(!await ask(approved?'同意当前措辞？':'撤回对当前版本的同意？',
                    [d.title,reply(d),...alerts].filter(Boolean).join('\n'))) return;
      await api('drafts/approve',{...identity,approved,round_token:d.round_token});
      await openDraft(id);
      status(approved?'已同意，仍待完成审阅':'已撤回同意');
    });
  };
  button(actions,'完成审阅并继续 →',async()=>{
    if(state.dirty) return status('请先保存或取消正在编辑的批注。',true);
    if(!await ask('完成本次审阅？',d.title+' · '+reply(d)+'\n'+
        (d.my_approval?'保留你已勾选的同意。':'未勾选同意，仅记录已审阅。'))) return;
    await api('drafts/reviewed',identity);
    page('list');
    await refresh(false);
    if(state.drafts.length) await openDraft(state.drafts[0].id);
    status('已完成 · '+d.title+' · '+reply(d));
  },'primary');
}

async function refresh(resume=true) {
  await load();
  const active=project(state.talk?.topicId);
  if (resume && state.view==='draft' && state.drafts.some(d=>d.id===state.id)) return openDraft(state.id);
  if (resume && state.view==='project' && project(state.topic)) return openProject(project(state.topic));
  if (resume && state.follow && active) return openProject(active);
  list();
}
async function readTalk() {
  if (state.busy) { state.pendingFollow=true; return; }
  const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
  if (state.busy) { state.pendingFollow=true; return; }
  const prev=state.talk;
  state.talk=parseTalkLocation(tab?.url);
  header();
  if(!state.user || state.talk?.topicId===prev?.topicId) return;
  if(state.dirty||state.view==='draft') {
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
$('reload').onclick=()=>task(async()=>{if(await canLeave()) await refresh()});
$('follow').onclick=()=>task(async()=>{
  state.follow=!state.follow;
  header();
  const active=project(state.talk?.topicId);
  if(state.follow && active) await openProject(active);
});
$('logout').onclick=()=>task(async()=>{
  if(!await ask('退出钱包登录？','此浏览器里的工作台也将退出，未提交内容会丢失。')) return;
  // The server requires the workbench HTTPS Origin for logout, including when the last
  // web tab is closed. Use one new, inactive tab. Never close a user's existing tab.
  const tab=await chrome.tabs.create({url:BASE+'/', active:false});
  try {
    const deadline=Date.now()+15000;
    let ready=false;
    while(Date.now()<deadline && !ready) {
      await new Promise(resolve=>setTimeout(resolve,150));
      const info=await chrome.tabs.get(tab.id);
      if(info.url && info.url!==BASE+'/') break;
      if(info.status!=='complete') continue;
      const ack=await chrome.tabs.sendMessage(tab.id,{type:'check-logout'}, {frameId:0}).catch(()=>null);
      ready=ack?.ok===true;
    }
    if(!ready) throw Error('工作台无法连接，请在工作台页面退出。');
    const result=await chrome.tabs.sendMessage(tab.id,
      {type:'wallet-logout',csrf:state.user.csrf_token},{frameId:0});
    if(!result?.ok) throw Error('退出未完成，请刷新核对登录账号。');
  } finally {
    const info=await chrome.tabs.get(tab.id).catch(()=>null);
    if(info && !info.active && info.url===BASE+'/') await chrome.tabs.remove(tab.id).catch(()=>{});
  }
  login();
});
chrome.tabs.onActivated.addListener(readTalk);
chrome.tabs.onUpdated.addListener((id,change,tab)=>{
  if(tab.active && (change.url || change.status==='complete')) readTalk();
});
window.addEventListener('focus',()=>{
  if(!state.user && !state.busy) task(()=>refresh());
});
// Clear the view when the wallet session expires or the browser switches accounts.
setInterval(()=>{
  if(!state.user || state.busy || document.hidden) return;
  const token=state.user.csrf_token;
  api('review-panel').then(user=>{
    if(!state.busy && state.user?.csrf_token===token && user.csrf_token!==token) login();
  }).catch(err=>{
    if(err.signedOut && !state.busy && state.user?.csrf_token===token) login();
  });
},60000);
task(async()=>{
  const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
  state.talk=parseTalkLocation(tab?.url);
  await refresh();
});
