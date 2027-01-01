let state=null,csrf="",currentTemplate="",currentKnowledge="",currentMeeting="",boardBucket="pre_review";
const CLIENT_BUILD="2.45.0";
let viewRevision=0;
let selectedTasks=new Set(),wlSelected=new Set(),miData=null,kbChunks=[],lastMeetingItems=null;
let meetingDraftPlan=null,meetingDraftBusy=false,meetingDraftProgressText="";
let currentAgendaWeek='',weeklyAgendaWeek='',boardImportBusy=false,boardImportResult=null;
const boardImportSelected=new Set(),meetingOpinionEdits=new Map();
let manualImportItems=[],manualDraftBusy=false,manualDraftMode='single';
const guestViews=new Set(['overview','board','timeline']);
const isGuest=()=>state?.session?.role==='guest';
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));
const fmtDate=s=>s?new Date(s).toLocaleString("zh-CN",{hour12:false}):"—";
const pageClientId=(crypto.randomUUID?crypto.randomUUID():`${Date.now()}-${Math.random()}`).replace(/[^a-zA-Z0-9_-]/g,'');
function clientSignal(action){return fetch(`/api/client/${action}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({client_id:pageClientId}),keepalive:true,cache:'no-store'}).catch(()=>{})}
window.addEventListener('pageshow',()=>clientSignal('open'));
window.addEventListener('pagehide',()=>{const body=new Blob([JSON.stringify({client_id:pageClientId})],{type:'application/json'});if(!navigator.sendBeacon('/api/client/close',body))clientSignal('close')});
setInterval(()=>clientSignal('heartbeat'),15000);
// Reviews, ballots and signed drafts use different parts of the session.
const forumMember=session=>(session?.forum_username||'').trim().replace(/^@/,'').toLowerCase();
function sameSessionIdentity(previous,next){
  return previous?.username===next?.username&&forumMember(previous)===forumMember(next)&&
    previous?.draft_identity?.account===next?.draft_identity?.account;
}
function captureReadSession(){
  const session=state?.session;
  const identity={username:session?.username,forum_username:session?.forum_username,
                  draft_identity:{account:session?.draft_identity?.account}};
  return ()=>session===state?.session&&sameSessionIdentity(identity,session);
}
function checkSessionIdentity(previous,next,path){
  if(!previous?.username||!sameSessionIdentity(previous,next)){
    clearAIKeyInputs();
    const message=path==='/api/drafts/edit'?'登录身份已变化，修改仍在编辑器中。请先保留正文，再重新登录。':
      '登录身份已变化，已停止操作。请先复制未提交的内容，再刷新页面核对账号。';
    throw Object.assign(new Error(message),{sessionChanged:true});
  }
}
async function api(path,options={},csrfRetry=true){
  const session=state?.session;
  const request={...options,headers:{"Content-Type":"application/json",...(options.headers||{})},cache:"no-store"};
  if(request.method&&request.method!=="GET")request.headers["X-CSRF-Token"]=csrf;
  const r=await fetch(path,request);
  let v;
  try{v=await r.json()}catch{v={error:`HTTP ${r.status}`}}
  if(r.status===403&&csrfRetry&&/CSRF/i.test(v.error||'')){
    const freshResponse=await fetch('/api/workbench',{cache:'no-store'});
    if(freshResponse.ok){
      const fresh=await freshResponse.json();
      checkSessionIdentity(session,fresh.session,path);
      if(typeof fresh.session.csrf_token!=='string'||!fresh.session.csrf_token.trim())throw new Error('登录会话已失效，请刷新页面后重试。');
      csrf=fresh.session.csrf_token;
      state=fresh;
      return api(path,options,false)
    }
  }
  if(r.status===409&&v.minutes_confirmation&&request.method==="POST"){
    const body=JSON.parse(request.body);
    if(!body.minutes_confirmation){
      const proof=await confirmOfflineMinutes(v.minutes_confirmation);
      if(!proof)throw Error('尚未确认线下依据，原有内容未写入。');
      checkSessionIdentity(session,state?.session,path);
      return api(path,{...options,body:JSON.stringify({...body,minutes_confirmation:proof})},csrfRetry);
    }
  }
  if(!r.ok)throw Object.assign(new Error(v.error||`HTTP ${r.status}`),{walletNetworks:v.wallet_login,walletOnly:v.wallet_only,reviewConfirmation:v.review_confirmation,approvalConfirmation:v.approval_confirmation,firstPaymentConfirmation:v.first_payment_confirmation,manualSave:v.manual_save,usd_change:v.usd_change,status:r.status,recoveryRequired:v.recovery_required});
  return v
}
// Only a liaison can reach this prompt. The server rechecks the current ballot
// and all revisions on submit. No evidence is copied into a public resolution.
function confirmOfflineMinutes(details){
  const dialog=document.createElement('dialog');
  dialog.className='comment-dialog';
  dialog.id='offlineMinutes';
  dialog.setAttribute('aria-labelledby','offlineMinutesTitle');
  dialog.innerHTML=`<form>
    <h3 id="offlineMinutesTitle">核对线下决议</h3>
    <p>下列事项缺少与本轮一致的线上多数。仅在表决委员已在线下明确同意结论和金额时补录。各项依据不同，请分开录入。</p>
    <ul>${details.items.map(item=>`<li>${esc([item.topic?'#'+item.topic:item.project,item.week,
      '第 '+item.round+' 轮',item.decision,item.budget,item.payout_ckb?item.payout_ckb+' CKB':''].filter(Boolean).join(' · '))}</li>`).join('')}</ul>
    <label>决议日期<input name="held_on" type="date" required></label>
    <label>来源<input name="source" required maxlength="1000" placeholder="例如会议名称和记录位置"></label>
    <fieldset><legend>实际同意的表决委员（至少两人）</legend>
      ${details.voters.map(name=>`<label><input type="checkbox" name="participants" value="${esc(name)}"> ${esc(name)}</label>`).join('')}
    </fieldset>
    <label>结论及金额的确认依据<textarea name="reason" class="short" required maxlength="1000"></textarea></label>
    <p class="muted">保存后将成为正式记录。补录依据仅进内部审计，不代投票。</p>
    <p role="alert"></p>
    <div class="actions"><button type="button">返回核对</button><button type="submit" class="primary">确认补录</button></div>
  </form>`;
  document.body.append(dialog);
  return new Promise(resolve=>{
    let confirmed=null;
    dialog.querySelector('button[type=button]').onclick=()=>dialog.close();
    dialog.querySelector('form').onsubmit=event=>{
      event.preventDefault();
      const data=new FormData(event.target);
      const participants=data.getAll('participants');
      if(participants.length<2||!data.get('reason').trim()||!data.get('source').trim()){
        dialog.querySelector('[role=alert]').textContent='请核对至少两位委员、来源和确认依据。';
        return;
      }
      confirmed={...Object.fromEntries(data),participants,fingerprint:details.fingerprint};
      dialog.close();
    };
    dialog.onclose=()=>{dialog.remove();resolve(confirmed)};
    dialog.showModal();
  });
}
function toast(value,bad=false){const el=$("#toast");el.hidden=false;el.textContent=typeof value==="string"?value:JSON.stringify(value,null,2);el.style.borderColor=bad?"#8b4250":"var(--success-line)";clearTimeout(el._timer);el._timer=setTimeout(()=>el.hidden=true,12000)}
function tag(s){return `<span class="tag ${esc(s)}">${esc(s||"unknown")}</span>`}
function empty(text){return `<div class="empty">${esc(text)}</div>`}
// Keep the existing view IDs for shortcuts, handoffs and unsaved-edit guards.
let lastReplyTab=null;
const demoViews=new Set(['overview','meeting-items','meetings','review','templates']);
function availableView(name){
  if(isGuest()&&!guestViews.has(name))return false;
  if(name==='notion'&&state?.config?.notion_enabled===false)return false;
  if(name==='funds')return !!globalThis.SparkFunds?.available();
  return true;
}
function visibleTab(tab){
  const name=tab.dataset.view;
  return availableView(name)&&(state?.session?.auth_method!=='demo'||demoViews.has(name));
}
function syncWorkspaceNav(name){
  const tabs=$$('#sectionNav .nav-item');
  const home=$('#sectionNav [data-view=overview]');
  home.textContent=state?.session?.committee_member?'待办':'总览';
  const section=tabs.find(tab=>tab.dataset.view===name)?.dataset.group;
  if(section==='reply')lastReplyTab={name,session:state?.session};
  const visible=tabs.filter(visibleTab);
  for(const item of $$('#nav .workspace-link')){
    item.hidden=!visible.some(tab=>tab.dataset.group===item.dataset.section);
    const selected=item.dataset.section===section;
    item.classList.toggle('active',selected);
    if(selected){
      item.setAttribute('aria-current','true');
      $('#sectionEyebrow').textContent=item.dataset.label;
      $('#sectionTitle').textContent=item.querySelector('span').textContent;
    }else item.removeAttribute('aria-current');
  }
  $('#nav .workspace-caption').hidden=$$('#nav .workspace-link:not([hidden])').length<=2;
  const nav=$('#sectionNav');
  nav.setAttribute('aria-label',$('#sectionTitle').textContent+'子页');
  for(const tab of tabs){
    tab.hidden=tab.dataset.group!==section||!visible.includes(tab);
    const selected=tab.dataset.view===name;
    tab.classList.toggle('active',selected);
    if(selected)tab.setAttribute('aria-current','page');
    else tab.removeAttribute('aria-current');
  }
  nav.hidden=nav.querySelectorAll('button:not([hidden])').length<2;
  const badges=$('#reviewIndicators');
  const target=section==='reply'?$('#sectionNav [data-view=review]'):$('#nav [data-section=reply]');
  if(badges.parentNode!==target)target.append(badges);
  if(isGuest())updateReviewBadge(0);
}
function switchView(name,{snapshot=false}={}){
  if(!availableView(name)||!document.getElementById('view-'+name))return false;
  const current=$('.view.active');
  if(current?.id==='view-review'&&name!=='review'&&!mayLeaveReview())return false;
  if(name!=='meeting-items')globalThis.SparkReader?.close(false);
  if(current?.id!=='view-'+name)viewRevision++;
  $$('.view').forEach(x=>x.classList.toggle('active',x.id===`view-${name}`));
  syncWorkspaceNav(name);
  if(!snapshot&&['tasks','meetings','review'].includes(name)&&!isGuest())refreshRecords(name);
  if(name==='overview')globalThis.CommitteeTasks?.refresh();else globalThis.CommitteeTasks?.leave();
  if(name==='funds')globalThis.SparkFunds?.refresh();else globalThis.SparkFunds?.leave();
  if(name==='audit')loadAudit();
  if(name==='meeting-items'){
    renderMeetingItems();
    if(!snapshot){loadForumWeekly();loadMeetingItems()}
  }
  if(name==='draft')loadOpinionDraftWeeks().catch(()=>{});
  if(name==='templates')loadLiaisonCorpus();
  if(name==='knowledge')ensureKbChunks();
  if(name==='notion'&&!state.notion_overview)loadNotionOverview();
  return true;
}

// Start the bundle only on wallet-enabled login screens. Importing it does
// not mount a connector, look up accounts or request a signature.
let walletModule, walletAttempt=0;
function loadWalletModule(){
  if(!walletModule){
    // A rejected dynamic import is cached by URL for the life of the page.
    const suffix=walletAttempt ? '?retry='+walletAttempt : '';
    walletModule=import('/static/wallet-auth.js'+suffix).catch(()=>{
      walletModule=null;
      walletAttempt++;
      throw new Error('钱包列表加载失败，请检查网络后重试。');
    });
  }
  return walletModule;
}
function askTeamLogin(message='', walletNetworks=[], allowAccessCode=true){
  const hasWallet=walletNetworks.length>0;
  return new Promise((resolve,reject)=>{
    const box=document.createElement('dialog');
    box.className='team-login';
    box.innerHTML=`
      <h2>${hasWallet ? '登录工作台' : '输入一次性访问密钥'}</h2>
      ${hasWallet ? '<p class="muted">请选择钱包所在网络，然后签署登录消息。</p><label>CKB 网络<select id="walletNetwork"></select></label><button type="button" id="walletLogin" class="primary">连接 CKB 钱包</button>' : ''}
      <p class="login-error" role="alert"></p>
      ${allowAccessCode ? `<form>
        <label>一次性访问密钥<input name="access_code" type="password" autocomplete="one-time-code"
          spellcheck="false" placeholder="XXXX-XXXX-XXXX-XXXX" required></label>
        <div class="actions"><button type="submit" ${hasWallet ? '' : 'class="primary"'}>用密钥登录</button></div>
      </form>` : ''}`;
    const input=box.querySelector('[name=access_code]');
    const error=box.querySelector('.login-error');
    const walletButton=box.querySelector('#walletLogin');
    let wallet;
    error.textContent=message;
    const cleanup=()=>{if(input)input.value='';wallet?.close();box.close();box.remove()};
    if(walletButton){
      void loadWalletModule().catch(()=>{}); // A click retries a failed preload.
      const networkSelect=box.querySelector('#walletNetwork');
      for(const network of walletNetworks){
        networkSelect.add(new Option(network==='testnet'?'测试网':'主网',network));
      }
      const reset=(reason='')=>{
        wallet?.close();
        wallet=undefined;
        error.textContent=reason;
        walletButton.textContent='连接 CKB 钱包';
        walletButton.disabled=false;
        networkSelect.disabled=false;
        walletButton.onclick=connect;
        if(document.activeElement!==networkSelect)walletButton.focus();
      };
      const fail=err=>reset(err.message||'钱包登录失败，请重试');
      const connect=async()=>{
        wallet?.close();
        walletButton.disabled=true;
        networkSelect.disabled=true;
        error.textContent='';
        const loading=document.createElement('dialog');
        loading.className='wallet-loading';
        loading.setAttribute('aria-label','加载钱包列表');
        loading.innerHTML='<span role="status">正在加载钱包列表…</span><button type="button">取消</button>';
        const pending={close:()=>{loading.close();loading.remove()}};
        wallet=pending;
        loading.oncancel=event=>{event.preventDefault();reset()};
        loading.querySelector('button').onclick=()=>reset();
        document.body.append(loading);
        loading.showModal();
        try{
          const {connectWallet}=await loadWalletModule();
          if(wallet!==pending||!box.open)return;
          pending.close();
          networkSelect.disabled=false;
          wallet=connectWallet({button:walletButton,request:api,network:networkSelect.value,fail,
            complete:walletSession=>{cleanup();resolve({walletSession})}});
        }catch(err){
          if(wallet===pending&&box.open)fail(err);
        }
      };
      networkSelect.onchange=()=>reset();
      walletButton.onclick=connect;
    }
    const form=box.querySelector('form');
    if(form)form.onsubmit=e=>{
      e.preventDefault();
      const access_code=input.value.trim();
      cleanup();
      resolve({access_code});
    };
    box.oncancel=()=>{cleanup();reject(new Error('已取消登录'))};
    document.body.append(box);
    box.showModal();
    (walletButton||input)?.focus();
  });
}
// Capture pending navigation before the login fragment is cleared. A retry
// of the workbench read must not discard the OAuth approval request.
const panelReviewLink=/^#(?:meeting-review|review(?:-draft-[1-9]\d{0,14})?)$/.exec(window.location.hash)?.[0];
let pendingAIRequest=new URLSearchParams(window.location.hash.slice(1)).get("ai_authorize");
function takeAccessCodeFromUrl(){const params=new URLSearchParams(window.location.hash.replace(/^#/,''));const code=(params.get('access_code')||'').trim();if(window.location.hash){history.replaceState(null,'',window.location.pathname+window.location.search)}return code}
async function load(){
  let autoCode=takeAccessCodeFromUrl(),fresh;
  try{fresh=await api('/api/workbench')}
  catch(error){
    if(error.status!==401)throw error;
    clearAIKeyInputs();
    if(error.walletOnly&&!error.walletNetworks?.length)throw new Error('钱包登录暂不可用');
    if(error.walletOnly)autoCode='';
    await teamLogin({autoCode,walletNetworks:error.walletNetworks,walletOnly:error.walletOnly});
    fresh=await api('/api/workbench');
  }
  // The local administrator may edit their Talk binding in Settings.
  const local=state?.config?.team_mode===false&&fresh.config?.team_mode===false&&
    state.session?.username==='local-admin'&&fresh.session?.username==='local-admin';
  if(state&&!local)checkSessionIdentity(state.session,fresh.session);
  state=fresh;
  csrf=state.session.csrf_token;
  render();
  SparkEdits.sync();
  window.SparkCalendar?.refresh();
  if(window.committeeAI){
    window.committeeAI(state,pendingAIRequest);
    pendingAIRequest=null;
  }
  if(!isGuest()){
    loadForumSettings();loadReviewBadge();
    if($('#view-meeting-items').classList.contains('active')){loadForumWeekly();loadMeetingItems()}
  }
  if(panelReviewLink)window.dispatchEvent(new Event('spark-review-ready'));
}
async function teamLogin({autoCode,walletNetworks=[],walletOnly=false}){
  requirePasswordTransport();
  let message='';
  if(autoCode){
    try{return await api('/api/login',{method:'POST',body:JSON.stringify({access_code:autoCode})})}
    catch(error){message=error.message}
  }
  while(true){
    const credentials=await askTeamLogin(message,walletNetworks,!walletOnly);
    if(credentials.walletSession)return credentials.walletSession;
    try{return await api('/api/login',{method:'POST',body:JSON.stringify(credentials)})}
    catch(error){message=error.message}
  }
}
function renderAccountBadge(){
  const {session,can_vote,can_confirm_week}=state;
  // Standalone administrators can confirm a week without a committee identity.
  const duty=can_vote?'表决委员':session.committee_member&&can_confirm_week?'联络员':session.role;
  $('#userBadge').textContent=isGuest()?'访客':`${session.username} · ${duty}`;
}
function render(){
  const guest=isGuest(),session=state.session;
  if(fundingEditor){
    const original=fundingEditor.session;
    if(guest||session.username!==original.username||session.forum_username!==original.forum_username)closeFunding();
    else if(fundingEditor.csrf===csrf&&session.role===original.role)fundingEditor.session=session;
  }
  document.body.classList.toggle('guest-access',guest);
  const currentView=$('.view.active')?.id.slice(5);
  $$('[data-committee-only]').forEach(item=>{item.hidden=guest});
  globalThis.SparkTour?.bind({
    surface:'web', account:session.forum_username||session.username||'',
    role:guest?'guest':state.can_vote?'voter':state.can_confirm_week?'liaison':'unknown'
  });
  if(!availableView(currentView))switchView('overview');
  else syncWorkspaceNav(currentView);
  const logout=$('#logout');
  logout.hidden=!state.config.team_mode;
  const refresh=$('#refresh');
  refresh.disabled=session.role==='viewer';
  refresh.title=refresh.disabled?'当前账号为只读角色，刷新和同步需要操作权限':'';

  window.ForumScan?.render();
  logout.textContent=session.auth_method==='wallet'?'退出钱包登录':'退出登录';
  $('.sidebar-foot small').hidden=state.config.team_mode;
  renderAccountBadge();
  const detached=state.config.notion_enabled===false;
  $('#mVerified').closest('article').hidden=guest||detached;
  $('#recentJobs').closest('section').hidden=guest||detached;
  for(const element of $$('[data-notion-only],#syncTrackingFunding,#importTrackingZip'))element.hidden=guest||detached;
  $('#connection').textContent=guest?'只读访问':detached?'独立运行':state.config.notion_configured?'Notion 手动确认':'Notion 待配置';
  globalThis.WritingReview?.bindSession();
  globalThis.CommitteeTasks?.refresh({records:state.records});
  if($('#view-funds.active'))globalThis.SparkFunds?.refresh();
  renderAISettingsAccess();
  renderOverview();renderBoardTabs();renderBoard();renderTimeline();
  if(guest){
    for(const modal of $$('#trackingDetail, #trackingConfirm, #agreementConfirm, #trackingTools, #importTrackingDialog'))modal.close();
    $('#agreementForm').reset();
    $('#agreementSummary').replaceChildren();
    $('#trackingRows').replaceChildren();
    $('#trackingDetailBody').replaceChildren();
    $('#trackingDetailBody').onclick=null;
    $('#trackingDetailName').textContent='';
    $('#trackingConfirmForm').reset();
    $('#trackingConfirmSummary').replaceChildren();
    $('#importTrackingRaw').value='';
    switchTimelineTab('posts');
    return;
  }
  renderTasks();renderProjectTracking();renderTemplates();renderDraftOptions();renderLinks();renderKnowledge();renderMeetings();renderNotion();renderSettings();
}
$('#logout').onclick=async()=>{
  if($('.view.active')?.id==='view-review'&&!mayLeaveReview())return;
  if((SparkEdits.hasUnsaved()||OpinionDrafts.any()||window.SparkReferences?.any())&&!confirm('仍有未保存的输入，退出登录会丢失这些内容。确认退出？'))return;
  const button=$('#logout');
  clearAIKeyInputs();
  button.disabled=true;
  try{
    await api('/api/logout',{method:'POST',body:'{}'});
    OpinionDrafts.clear();
    window.SparkReferences?.clear();
    leavingWorkbench=true;location.replace('/');
  }catch(error){
    button.disabled=false;
    toast(error.message,true);
  }
};

function boardClassified(){return state.board?.classified||{}}
function preReview(){return boardClassified().spark_program?.pre_review||[]}
function nonProposal(){return boardClassified().spark_program?.non_proposal||[]}
function officialPosts(){return boardClassified().spark_program?.official||[]}
function renderOverview(){const tasks=state.tasks||[],jobs=state.jobs||[],b=boardClassified();$("#mOpen").textContent=tasks.filter(x=>!x.done).length;$("#mProgress").textContent=(b.in_progress||[]).length;$("#mMeeting").textContent=(b.submitted||[]).length+(b.pending||[]).length+preReview().length;$("#mVerified").textContent=jobs.filter(x=>x.status==='verified').length;$("#recentTasks").innerHTML=tasks.slice(0,6).map(taskCard).join('')||empty('暂无任务');$("#recentJobs").innerHTML=jobs.slice(0,6).map(jobCard).join('')||empty('暂无同步作业');$("#overviewTimeline").innerHTML=(state.timeline||[]).slice(0,8).map(p=>`<div class="compact-row"><span>${esc((p.created_at||'').slice(0,10))}</span><a href="${esc(p.url)}" target="_blank" rel="noreferrer">${esc(p.title)}</a><span>${esc(p.author||'')}</span></div>`).join('')||empty('刷新看板后显示动态')}
function taskCard(t){return `<article class="item"><div><strong>${esc(t.title)}</strong><p>${esc(t.project||t.note||'')}</p></div>${t.done?tag('verified'):tag(t.automation_step?'pending':'open')}</article>`}
function jobStatusRow(j,grouped=false){
  const title=grouped?j.workflow:j.project_name||j.workflow;
  const topic=String(j.topic_id||''), floor=String(j.payload?.post_number||'');
  const source=j.workflow==='weekly'&&/^[1-9]\d{0,14}$/.test(topic)&&/^[1-9]\d{0,8}$/.test(floor)?
    ` · <a href="https://talk.nervos.org/t/${topic}/${floor}" target="_blank" rel="noreferrer">第 ${floor} 楼 ↗</a>`:'';
  const skip=j.workflow==='weekly'&&j.status==='needs_input'&&!j.weekly_overlap;
  const sub=grouped?'帖子':j.workflow+' ·';
  const key=esc(j.idempotency_key);
  return `<div class="item"><div><strong>${esc(title)}</strong><p class="muted"><small>${esc(sub)} ${esc(topic)}${source}${!grouped&&j.applicant?' · 申请人 '+esc(j.applicant):''}</small></p>
    ${j.weekly_overlap?'<p>历史周报范围重叠，已保留原始记录。外部同步前需逐楼核对。</p>':''}
    <p>${esc(j.last_error||'')}</p><div>${(j.steps||[]).map(s=>tag(s.step+' · '+s.status)).join(' ')}${j.stale?tag('已被覆盖'):''}</div>
    ${j.payload&&!j.stale&&!j.weekly_overlap&&!['verified','core_verified','ignored'].includes(j.status)?`<button class="load-job" data-key="${key}">载入修正</button>`:''}
    ${skip||j.stale?`<button class="dismiss-job" data-key="${key}">${skip?'跳过此楼':'忽略'}</button>`:''}</div>${tag(j.status)}</div>`;
}
function jobCard(j){return jobStatusRow(j)}

/* ============================== 任务页 ============================== */
const QUICK_TASKS=["更新 Notion Dashboard","Nervos Talk 回帖","Nervos Talk 发帖","跟进周报","中期审核","准备结项","撰写报告"];
function quickTaskType(title){if(/Notion/.test(title))return"更新 Notion Dashboard";if(/回帖/.test(title))return"Nervos Talk 回帖";if(/发帖/.test(title))return"Nervos Talk 发帖";if(/周报/.test(title))return"周报跟进";if(/审核|中期/.test(title))return"中期审核";if(/结项|报告/.test(title))return"结项处理";return"其他"}
function renderQuickAdd(){$("#quickAddBar").innerHTML=QUICK_TASKS.filter(t=>state?.config?.notion_enabled!==false||!t.includes('Notion')).map(t=>`<button class="quick-add-btn" data-title="${esc(t)}">＋ ${esc(t)}</button>`).join('');$$('.quick-add-btn').forEach(x=>x.onclick=async()=>{const title=x.dataset.title;try{await api('/api/tasks',{method:'POST',body:JSON.stringify({title,type:quickTaskType(title),project:'',deadline:'',note:'',link:''})});await load();toast(`已添加任务：${title}`)}catch(e){toast(e.message,true)}})}
function taskMatches(t){const q=$("#taskSearch").value.toLowerCase(),f=$("#taskFilter").value;if(f==='open'&&t.done)return false;if(f==='done'&&!t.done)return false;return !q||[t.title,t.type,t.project,t.note].join(' ').toLowerCase().includes(q)}
function updateTaskSelectionUI(){const rows=$$("#taskRows .row-check");const visible=[...rows].map(x=>Number(x.dataset.id));const selVisible=visible.filter(id=>selectedTasks.has(id));$("#selectAllTasks").checked=rows.length>0&&selVisible.length===rows.length;$("#selectedTaskCount").textContent=`已选 ${selectedTasks.size} 项`}
function renderTaskArchive(rows){
  const canRestore=state.session.role!=='viewer';
  $("#archivedTaskRows").innerHTML=rows.map(t=>`
    <article class="item">
      <details>
        <summary>#${t.id} · ${esc(t.title)} · ${t.done?'已完成':'未完成'}</summary>
        <p>${esc(t.project||'')} · 创建于 ${esc(fmtDate(t.created_at))} · 归档于 ${esc(fmtDate(t.archived_at))}</p>
        ${t.deadline?`<p>截止日期 ${esc(t.deadline)}</p>`:''}
        ${t.completed_at?`<p>完成于 ${esc(fmtDate(t.completed_at))}</p>`:''}
        <p class="pre-wrap">${esc(t.note||'无备注')}</p>
        ${/^https?:\/\//i.test(t.link)?`<a href="${esc(t.link)}" target="_blank" rel="noreferrer">打开原帖</a>`:''}
      </details>
      ${canRestore?`<button data-restore-task="${t.id}">恢复任务</button>`:''}
    </article>`).join('')||empty('没有符合条件的归档任务');
  $$('#archivedTaskRows [data-restore-task]').forEach(button=>button.onclick=async()=>{
    if(!confirm('恢复到原来的任务列表并保留原完成状态？'))return;
    button.disabled=true;
    try{
      await api('/api/tasks/'+button.dataset.restoreTask+'/restore',{method:'POST',body:'{}'});
      await load();
      toast('已恢复原任务');
    }catch(e){toast(e.message,true)}finally{button.disabled=false}
  });
  const save=$("#exportTaskArchive");
  save.disabled=!rows.length;
  save.textContent='导出归档 JSON（'+rows.length+'）';
  save.onclick=()=>{
    const url=URL.createObjectURL(new Blob([JSON.stringify(rows,null,2)],{type:'application/json'}));
    const a=document.createElement('a');
    a.href=url;
    a.download='spark-pre-review-archive.json';
    a.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
}
function renderTasks(){
  renderRecordTasks();
  const archived=state.archived_tasks||[],showArchive=$("#taskFilter").value==='archive';
  $('#taskFilter option[value="archive"]').textContent='旧预审归档（'+archived.length+'）';
  $('#activeTaskList').hidden=$('#addTask').hidden=showArchive;
  $('#archivedTasks').hidden=!showArchive;
  if(showArchive){
    selectedTasks.clear();
    $('#taskDetail').hidden=true;
    renderTaskArchive(archived.filter(taskMatches));
    return;
  }
  renderQuickAdd();const rows=(state.tasks||[]).filter(taskMatches);$("#taskRows").innerHTML=rows.map(t=>`<tr class="task-row" data-id="${t.id}"><td><input class="check row-check" data-id="${t.id}" type="checkbox" ${selectedTasks.has(t.id)?'checked':''}></td><td><input class="check task-toggle" data-id="${t.id}" type="checkbox" ${t.done?'checked':''} ${t.verification_gated?'disabled title="由 Notion 回读验证自动完成"':''}></td><td><span class="task-title" data-detail="${t.id}">${esc(t.title)}</span>${t.note?`<br><small>${esc(t.note.slice(0,160))}</small>`:''}</td><td>${esc(t.type)}</td><td>${esc(t.project)}</td><td>${esc(t.deadline)}</td><td><button class="task-edit" data-id="${t.id}">编辑</button> ${!t.verification_gated?`<button class="task-delete danger" data-id="${t.id}">删除</button>`:''}${t.link?` <a href="${esc(t.link)}" target="_blank" rel="noreferrer">打开</a>`:''}</td></tr>`).join('')||`<tr><td colspan="7">${empty('没有符合条件的任务')}</td></tr>`;
$$('.task-toggle').forEach(x=>x.onchange=()=>toggleTask(x));$$('.task-edit').forEach(x=>x.onclick=()=>openTask(state.tasks.find(t=>t.id===Number(x.dataset.id))));$$('.task-delete').forEach(x=>x.onclick=async()=>{if(!confirm('确定删除此任务？'))return;try{await api(`/api/tasks/${x.dataset.id}`,{method:'DELETE'});selectedTasks.delete(Number(x.dataset.id));await load()}catch(e){toast(e.message,true)}});
$$('.row-check').forEach(x=>x.onchange=()=>{const id=Number(x.dataset.id);if(x.checked)selectedTasks.add(id);else selectedTasks.delete(id);updateTaskSelectionUI()});
$$('.task-title').forEach(x=>x.onclick=()=>showTaskDetail(Number(x.dataset.detail)));
$$('tr.task-row').forEach(tr=>tr.ondblclick=e=>{if(e.target.closest('input,button,a'))return;const id=Number(tr.dataset.id);openTaskLink(id)});updateTaskSelectionUI()}
function showTaskDetail(id){const t=(state.tasks||[]).find(x=>x.id===id);if(!t)return;const el=$("#taskDetail");el.hidden=false;el.innerHTML=`<div class="panel-head"><h2>${esc(t.title)}</h2><div><button id="copyTaskNote">复制备注</button><button id="closeTaskDetail">关闭</button></div></div><div class="facts"><div><span>类型</span><strong>${esc(t.type||'—')}</strong></div><div><span>项目</span><strong>${esc(t.project||'—')}</strong></div><div><span>截止</span><strong>${esc(t.deadline||'—')}</strong></div><div><span>链接</span><strong>${t.link?`<a href="${esc(t.link)}" target="_blank" rel="noreferrer">${esc(t.link)}</a>`:'—'}</strong></div><div><span>创建</span><strong>${esc(fmtDate(t.created_at))}</strong></div><div><span>完成</span><strong>${esc(fmtDate(t.completed_at))}</strong></div></div><p class="pre-wrap">${esc(t.note||'无备注')}</p>`;$("#copyTaskNote").onclick=()=>navigator.clipboard.writeText(t.note||t.title||'').then(()=>toast('已复制'));$("#closeTaskDetail").onclick=()=>el.hidden=true}
async function openTaskLink(id){try{const v=await api('/api/tasks/open-link',{method:'POST',body:JSON.stringify({id})});if(v.mode==='private')toast('已在无痕窗口打开（请手动登录论坛）')}catch(e){toast(e.message,true)}}
async function batchTasks(action){if(selectedTasks.size===0)return toast('请先勾选任务',true);if(action==='delete'&&!confirm(`确定删除选中的 ${selectedTasks.size} 个任务？`))return;try{const v=await api('/api/tasks/batch',{method:'POST',body:JSON.stringify({ids:[...selectedTasks],action})});selectedTasks.clear();await load();const parts=[];if(v.completed)parts.push(`完成 ${v.completed.length}`);if(v.deleted)parts.push(`删除 ${v.deleted.length}`);if(v.skipped)parts.push(`跳过 ${v.skipped.length}（已归档、不可用或需 Notion 核验）`);toast('批量操作：'+parts.join('，'))}catch(e){toast(e.message,true)}}
function exportTasksMd(){const rows=(state.tasks||[]).filter(taskMatches);const lines=['# 任务清单','',`| 状态 | 任务 | 类型 | 项目 | 截止 |`,'| --- | --- | --- | --- | --- |',...rows.map(t=>`| ${t.done?'✅':'⬜'} | ${t.title.replace(/\|/g,'/')} | ${t.type||''} | ${(t.project||'').replace(/\|/g,'/')} | ${t.deadline||''} |`)].join('\n');const blob=new Blob([lines],{type:'text/markdown'}),a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='spark-tasks.md';a.click();URL.revokeObjectURL(a.href)}
async function toggleTask(el){
  const checked=el.checked;
  try{
    await api(`/api/tasks/${el.dataset.id}/toggle`,{method:'POST',body:'{}'});
    // Keep the saved value on screen even if the following reload fails.
    const task=state.tasks?.find(t=>String(t.id)===el.dataset.id);
    if(task)task.done=checked;
  }catch(e){el.checked=!checked;toast(e.message,true);if(e.sessionChanged)return}
  try{await load()}catch(e){toast(e.message,true)}
}
function openTask(t={}){$("#taskDialogTitle").textContent=t.id?'编辑任务':'新增任务';for(const [id,key] of [['taskId','id'],['taskTitle','title'],['taskType','type'],['taskProject','project'],['taskDeadline','deadline'],['taskLink','link'],['taskNote','note']])$(`#${id}`).value=t[key]||'';$("#taskDialog").showModal()}
async function saveTask(){const id=$("#taskId").value,payload={title:$("#taskTitle").value,type:$("#taskType").value,project:$("#taskProject").value,deadline:$("#taskDeadline").value,link:$("#taskLink").value,note:$("#taskNote").value};if(!payload.title)return toast('请输入任务名称',true);await api(id?`/api/tasks/${id}/update`:'/api/tasks',{method:'POST',body:JSON.stringify(payload)});$("#taskDialog").close();await load()}

/* ============================== 项目看板 ============================== */
const buckets=[['pre_review','Pre-review'],['official','Official'],['submitted','Submitted'],['pending','Pending'],['in_progress','In Progress'],['rejection','Rejection'],['completion','Completion'],['closure','Closure']];
function bucketItems(bucket){const c=boardClassified();if(bucket==='pre_review')return[...preReview(),...nonProposal()];if(bucket==='official')return officialPosts();return c[bucket]||[]}
function whitelistMap(){return state.board_whitelist||{}}
function renderBoardStats(){const wl=Object.keys(whitelistMap()).length;const stats=[['Pre-review',preReview().length+nonProposal().length],['Official',officialPosts().length],['Submitted',(boardClassified().submitted||[]).length],['Pending',(boardClassified().pending||[]).length],['In-Progress',(boardClassified().in_progress||[]).length],['Rejection',(boardClassified().rejection||[]).length],['Completion',(boardClassified().completion||[]).length],['Closure',(boardClassified().closure||[]).length],['白名单',wl]];$("#boardStats").innerHTML=stats.map(([n,v])=>`<div class="stat-card"><span>${n}</span><strong>${v}</strong></div>`).join('')}
function renderBoardTabs(){renderBoardStats();$("#boardTabs").innerHTML=buckets.map(([k,n])=>`<button data-bucket="${k}" class="${k===boardBucket?'active':''}">${n} · ${bucketItems(k).length}</button>`).join('');$$('[data-bucket]').forEach(x=>x.onclick=()=>{boardBucket=x.dataset.bucket;renderBoardTabs();renderBoard()})}
function boardPrefix(p){const wl=whitelistMap(),pid=String(p.id);if(wl[pid])return{cls:'wl',text:`W→${wl[pid]}`};if(officialPosts().some(x=>String(x.id)===pid))return{cls:'official',text:'Official'};if(p.ai_classified==='non_proposal')return{cls:'non',text:'X'};if(p.ai_classified==='proposal')return{cls:'prop',text:'P'};return null}
function filteredBoardItems(){
  const items=bucketItems(boardBucket);
  if(boardBucket!=='pre_review')return items;
  const query=$('#boardPreReviewSearch').value.trim().toLowerCase();
  return items.filter(item=>[item.title,item.author,item.original_poster_username,item.id].join(' ').toLowerCase().includes(query));
}
function renderBoard(){
  const items=filteredBoardItems();
  const proposals=new Set(preReview().map(item=>String(item.id)));
  // A stale Pre-review tag may coexist with an official status on the board.
  // Mirror the import endpoint so one such card cannot block a bulk selection.
  for(const [bucket] of buckets){
    if(bucket!=='pre_review')for(const item of bucketItems(bucket))proposals.delete(String(item.id));
  }
  for(const item of nonProposal())proposals.delete(String(item.id));
  for(const id of boardImportSelected)if(!proposals.has(id))boardImportSelected.delete(id);
  $("#boardUpdated").textContent=state.board?.last_update?'最后刷新：'+fmtDate(state.board.last_update):'尚未刷新';
  $("#boardGrid").innerHTML=items.map(item=>projectCard(item,boardBucket==='pre_review'&&proposals.has(String(item.id)))).join('')||empty('没有符合条件的项目');
  $$('.wl-check').forEach(x=>x.onchange=()=>{if(x.checked)wlSelected.add(x.dataset.id);else wlSelected.delete(x.dataset.id);updateWlBar()});
  $$('.board-import-check').forEach(input=>input.onchange=()=>{
    if(input.checked)boardImportSelected.add(input.dataset.id);else boardImportSelected.delete(input.dataset.id);
    updateBoardPreReviewTools();
  });
  if(!isGuest())$$('#boardGrid .card').forEach(card=>{
    window.SparkLifecycle?.boardButton(card);
    let clickTimer;
    card.onclick=event=>{
      if(event.target.closest('input,button,a,select,label'))return;
      clearTimeout(clickTimer);clickTimer=setTimeout(()=>jumpToTracking(card.dataset.topic),230);
    };
    card.ondblclick=event=>{
      clearTimeout(clickTimer);
      if(event.target.closest('input,button,a,select,label'))return;
      if(card.dataset.url)window.open(card.dataset.url,'_blank');
    };
  });
  updateWlBar();updateBoardPreReviewTools();
}
function projectCard(p,canImport){
  const pre=boardPrefix(p),id=String(p.id),wl=whitelistMap();
  if(isGuest())return `<article class="card"><h3>${guestTopicLink(p)}</h3><p>${esc(p.author||p.original_poster_username||'未知作者')} · ${esc((p.created_at||'').slice(0,10))}</p><div class="meta">${(p.tags||[]).map(tag).join('')}${tag((p.posts_count||0)+' 回复')}</div></article>`;
  const selection=canImport?`<label class="inline-check"><input class="check board-import-check" data-id="${esc(id)}" type="checkbox" ${boardImportSelected.has(id)?'checked':''}>纳入上会项目</label>`:'';
  return `<article class="card" data-topic="${esc(id)}" data-url="${esc(p.url||'')}"><h3><label class="inline-check" title="加入白名单"><input class="check wl-check" data-id="${esc(id)}" type="checkbox" ${wl[id]?'checked':''}></label> ${pre?`<span class="board-prefix ${pre.cls}">[${esc(pre.text)}]</span> `:''}<button class="jump-tracking card-track" data-topic="${esc(id)}" title="查看项目跟踪">${esc(p.title)}</button> <a href="${esc(p.url)}" target="_blank" rel="noreferrer" title="打开原帖" aria-label="打开原帖">↗</a></h3><p>${esc(p.author||p.original_poster_username||'未知作者')} · ${esc((p.created_at||'').slice(0,10))}${p.ai_classify_reason?` · ${esc(p.ai_classify_reason)}`:''}</p><div class="meta">${(p.tags||[]).map(x=>tag(x)).join('')}${tag((p.posts_count||0)+' 回复')}</div><div class="actions"><button class="use-draft" data-url="${esc(p.url)}">用于起草</button>${selection}</div></article>`;
}
function updateBoardPreReviewTools(){
  const panel=$('#boardPreReviewTools');
  panel.hidden=boardBucket!=='pre_review';
  if(panel.hidden||isGuest())return;
  const checkboxes=$$('.board-import-check'),selectAll=$('#boardPreReviewSelectAll');
  const checked=checkboxes.filter(input=>input.checked).length;
  const viewer=state?.session?.role==='viewer';
  selectAll.checked=Boolean(checked)&&checked===checkboxes.length;
  selectAll.indeterminate=checked>0&&checked<checkboxes.length;
  selectAll.disabled=viewer||boardImportBusy||!checkboxes.length;
  checkboxes.forEach(input=>input.disabled=viewer||boardImportBusy);
  const button=$('#boardPreReviewImport');
  button.disabled=viewer||boardImportBusy||!boardImportSelected.size;
  button.textContent=boardImportSelected.size?'导入 '+boardImportSelected.size+' 项到上会项目':'导入上会项目';
  $('#boardPreReviewOpen').hidden=!boardImportResult;
  $('#boardPreReviewStatus').textContent=boardImportBusy?'正在导入…':boardImportResult?
    reviewWeekLabel(boardImportResult.week)+' · 已纳入 '+boardImportResult.count+' 项':'';
}
$('#boardPreReviewSearch').oninput=renderBoard;
$('#boardPreReviewSelectAll').onchange=event=>{
  for(const input of $$('.board-import-check')){
    input.checked=event.target.checked;
    if(input.checked)boardImportSelected.add(input.dataset.id);else boardImportSelected.delete(input.dataset.id);
  }
  updateBoardPreReviewTools();
};
$('#boardPreReviewImport').onclick=async()=>{
  boardImportBusy=true;updateBoardPreReviewTools();
  try{
    boardImportResult=await api('/api/meeting-items/pre-review/import',{method:'POST',
      body:JSON.stringify({ids:[...boardImportSelected]})});
    boardImportSelected.clear();renderBoard();
    await refreshRecords('meeting-items');
  }catch(error){toast(error.message,true)}
  finally{boardImportBusy=false;updateBoardPreReviewTools()}
};
$('#boardPreReviewOpen').onclick=()=>switchView('meeting-items');
function guestTopicLink(post){return `<a href="${esc(post.url)}" target="_blank" rel="noreferrer">${esc(post.title)}</a>`}
function updateWlBar(){$("#wlCount").textContent=`已选中 ${wlSelected.size} 个帖子`;$("#wlAdd").disabled=wlSelected.size===0||!$("#wlTarget").value}
async function addWhitelist(){const target=$("#wlTarget").value;if(!target||wlSelected.size===0)return;try{const v=await api('/api/board/whitelist',{method:'POST',body:JSON.stringify({ids:[...wlSelected],target})});wlSelected.clear();$("#wlStatus").textContent=`已添加 ${v.added?.length||0} 个帖子 → ${target}`;await load()}catch(e){toast(e.message,true)}}

let timelineRejectionsCollapsed=true;
function renderTimeline(){const q=$("#timelineSearch").value.toLowerCase(),limit=Number($("#timelineLimit").value||50),rejectedIds=new Set((boardClassified().rejection||[]).map(p=>String(p.id)));const matched=(state.timeline||[]).filter(p=>!q||[p.title,p.author,(p.tags||[]).join(' ')].join(' ').toLowerCase().includes(q)),rejected=matched.filter(p=>rejectedIds.has(String(p.id))),rows=(timelineRejectionsCollapsed?matched.filter(p=>!rejectedIds.has(String(p.id))):matched).slice(0,limit);$("#toggleRejectedTimeline").textContent=timelineRejectionsCollapsed?`展开被拒绝帖子 (${rejected.length})`:'折叠被拒绝帖子';$("#timelineFoldStatus").textContent=timelineRejectionsCollapsed&&rejected.length?`已隐藏 ${rejected.length} 条 Rejection 记录`:'';$("#timelineRows").innerHTML=rows.map(p=>`<tr class="timeline-track-row" data-topic="${esc(String(p.id))}"><td>${esc((p.created_at||'').slice(0,10))}</td><td>${isGuest()?guestTopicLink(p):`<button class="jump-tracking timeline-track-title" data-topic="${esc(String(p.id))}" title="查看项目跟踪">${esc(p.title)}</button> <a href="${esc(p.url)}" target="_blank" rel="noreferrer" title="打开原帖" aria-label="打开原帖">↗</a>`}</td><td>${esc(p.author)}</td><td>${(p.tags||[]).map(tag).join(' ')}</td><td>${p.posts_count||0}</td></tr>`).join('')||`<tr><td colspan="5">${empty(timelineRejectionsCollapsed&&rejected.length?'其余记录为空；被拒绝帖子已折叠':'暂无数据')}</td></tr>`}
function switchTimelineTab(name){
  if(isGuest()&&name!=='posts')return;
  for(const tab of $$('[data-timeline-tab]'))tab.classList.toggle('active',tab.dataset.timelineTab===name);
  $('#timelinePostsPane').hidden=name!=='posts';
  $('#timelineTrackingPane').hidden=name!=='tracking';
  if(name==='tracking')renderProjectTracking();
}
function trackingHistory(row){
  const stages=row.stages||[];
  if(!stages.length)return '<span class="muted">尚未抓取帖子阶段</span>';
  const hasPost=e=>Number.isSafeInteger(e.post_number)&&e.post_number>0;
  const pending=stages.filter(e=>hasPost(e)&&e.status==='Pending').length;
  const entries=stages.map(e=>{
    if(!hasPost(e))return `<div><span class="muted">仅标签</span> ${tag(e.status)}</div>`;
    const floor='#'+e.post_number;
    const link=/^https?:\/\//i.test(e.url||'')?trackingLink(e.url,floor):`<span>${floor}</span>`;
    const note=e.disputed?'后续有更正，待核对':e.conditional?'有条件通过':'';
    return `<div><span>${esc(e.date||'—')}</span> ${tag(e.status)} ${link}<small>${note?note+' · ':''}${esc(e.summary||'')}</small></div>`;
  }).join('');
  return `<details class="tracking-history"><summary>${stages.length} 个阶段 · Pending ${pending} 次</summary>${entries}</details>`;
}
function trackingValidDate(value){
  return typeof value==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(value)&&
    Number.isFinite(Date.parse(value))&&new Date(value).toISOString().slice(0,10)===value;
}
function trackingDateCell(row,field,category=trackingCategory(row)){
  const value=row[field], source=row.date_sources?.[field];
  const matchesReply=(status,date,number)=>{
    const replies=(row.stages||[]).filter(e=>Number.isSafeInteger(e.post_number)&&e.post_number>1);
    const last=replies.at(-1);
    return last&&!last.conditional&&!last.disputed&&last.status===status&&last.date===date&&last.post_number===number;
  };
  const beforeProposal=date=>trackingValidDate(row.proposal_date)&&date<row.proposal_date;
  const beforeStart=date=>trackingValidDate(row.start_date)&&date<row.start_date;
  const marked=(date,label,title,warning=false)=>
    `<span title="${esc(title)}">${esc(date)}<br><small class="${warning?'tag pending':'muted'}">${esc(label)}</small></span>`;
  const fieldReview=row.review?.fields?.find(f=>f.field===field&&f.current===(value||''));
  if(fieldReview&&['pending','deferred','accepted','kept','manual'].includes(fieldReview.status)){
    const warning=['pending','deferred'].includes(fieldReview.status);
    return marked(value||'—',trackingLabels[fieldReview.status],fieldReview.reason||'查看复核详情',warning);
  }
  if(!value){
    const estimate=row.planned_estimate;
    if(field!=='planned_completion'||category!=='In-Progress'||!estimate)return '—';
    const {anchor,duration,post_number:number,value:date}=estimate;
    if(!trackingValidDate(anchor)||!trackingValidDate(date)||date<=anchor||!duration||
       beforeProposal(anchor)||beforeStart(date)||
       !matchesReply('In-Progress',anchor,number))return '—';
    return marked(date,'估算',`按第 ${number} 楼批准日起算，${anchor} + ${duration}，仅供参考`);
  }
  const actual=field==='actual_completion';
  const imported=source?.kind==='import'&&source.value===value;
  const committee=actual&&source?.kind==='committee'&&source.value===value&&
    matchesReply('Completion',value,source.post_number);
  const reasons=[];
  if(!trackingValidDate(value))reasons.push('日期格式无效');
  else if(beforeProposal(value))reasons.push('日期早于提案发帖日');
  else if(field!=='start_date'&&beforeStart(value))
    reasons.push(actual?'实际结项日早于开始日':'计划结项日早于开始日');
  else if(field==='start_date'&&[row.planned_completion,row.actual_completion].some(d=>trackingValidDate(d)&&d<value))
    reasons.push('开始日晚于计划或实际结项日');
  if(actual&&category!=='Completion')
    reasons.push(category==='In-Progress'?'项目仍在进行中':category==='Closure'?'关停不代表结项':'当前阶段未结项');
  const human=['manual','reviewed'].includes(source?.kind)&&source.value===value;
  if(!human&&!imported&&!committee)reasons.push(source?'来源与日期或回帖不符':'缺少日期来源');
  if(reasons.length)return marked(value,'待核对',reasons.join('，'),true);
  if(human)return marked(value,'人工复核',trackingWhen(source.at));
  if(imported)return marked(value,'导入值','来自表格导入，未经人工确认');
  return marked(value,`委员会 #${source.post_number}`,`委员会第 ${source.post_number} 楼结项回帖`);
}
function relatedPostTarget(id){const target=whitelistMap()[String(id)];if(!['pre_review','submitted','pending','in_progress','rejection','completion','closure'].includes(target))return '';const c=boardClassified(),post=(state.timeline||[]).find(p=>String(p.id)===String(id))||Object.values(c).flatMap(x=>Array.isArray(x)?x:[]).find(p=>String(p.id)===String(id));if(!post)return '';const author=String(post.original_poster_username||post.username||post.author||'').toLowerCase().trim();if(!author||['xingtianchunyan','zz_tovarishch','yixiu.ckbfans.bit','hanssen'].includes(author))return '';const tags=(post.tags||[]).map(t=>String(t).toLowerCase().replaceAll('_','-'));if(tags.some(t=>['pre-review','submitted','pending','in-progress','rejection','completion','closure'].includes(t)))return '';return ({pre_review:'Pre-review',submitted:'Submitted',pending:'Pending',in_progress:'In-Progress',rejection:'Rejection',completion:'Completion',closure:'Closure'})[target]}
// Use only confirmed outcomes. Forum labels and external tracker rows are never rewritten.
let outcomeWeeks, trackedOutcomes = new Map();
function trackingOutcome(id){
  if(outcomeWeeks!==state.weeks){
    outcomeWeeks=state.weeks;
    trackedOutcomes=new Map();
    for(const group of outcomeWeeks||[]){
      for(const r of group.rows||[]){
        const topic=String(r.topic_id);
        const expired=r.phase==='pending'&&r.decision==='因超时关停'&&r.status==='已发布';
        if((!r.review_scene&&!expired)||r.past_round||!['host','manual'].includes(r.source)||
           r.status==='待核对'||trackedOutcomes.has(topic))continue;
        const status=['通过并结项','部分通过并结项'].includes(r.decision)?'Completion':
          expired||r.decision?.startsWith('关停')?'Closure':'';
        trackedOutcomes.set(topic,{status, label:r.decision});
      }
    }
  }
  return trackedOutcomes.get(String(id));
}
function trackingStageCheck(row){
  return typeof row?.stage_check?.effective==='string'?row.stage_check:null;
}
function trackingCategory(row){
  const check=trackingStageCheck(row);
  // An explicitly unknown stage is also authoritative. Only old responses use local evidence.
  if(check)return check.related?'申请人有话说':check.effective||'Unknown';
  const id=String(row.topic_id),c=boardClassified();
  if(relatedPostTarget(id)||row.current_status==='申请人有话说')return '申请人有话说';
  const outcome=trackingOutcome(id);
  if(outcome?.status)return outcome.status;
  for(const [bucket,label] of [['in_progress','In-Progress'],['pending','Pending'],['submitted','Submitted'],
      ['completion','Completion'],['closure','Closure'],['rejection','Rejection']]){
    if((c[bucket]||[]).some(post=>String(post.id)===id))return label;
  }
  if((c.spark_program?.pre_review||[]).some(post=>String(post.id)===id))return 'Pre-review';
  return row.current_status||'Unknown';
}
function trackingStageName(stage){
  const names={'In-Progress':'在研',Completion:'已结项',Closure:'已关停',Rejection:'已拒绝'};
  return Object.hasOwn(names,stage)?names[stage]:stage||'无记录';
}
function trackingStageNotice(row){
  const check=trackingStageCheck(row);
  if(!check?.needs_review)return '';
  return `阶段待核 · 看板 ${trackingStageName(check.board)} / 时间线 ${trackingStageName(check.tracked)}`;
}
function trackingDecisionLabel(row){
  const check=trackingStageCheck(row), outcome=trackingOutcome(row.topic_id);
  if(!check)return outcome?.label;
  if(check.related)return '';
  if(check.decision)return outcome?.status===check.decision?outcome.label:trackingStageName(check.decision);
  // Keep non-terminal meeting notes. A stale local terminal result is not a decision.
  return outcome?.status?'':outcome?.label;
}
function trackingLink(url,label){return /^https?:\/\//i.test(url||'')?`<a href="${esc(url)}" target="_blank" rel="noreferrer">${esc(label)}</a>`:'—'}
// Match the reply parser without changing the stored Talk title or a manually set name.
function replyTitleParts(raw){
  const value=String(raw||'').trim().replace(/\s+/g,' ').replace(/^[#＃]\d+\s+/,'').replace(/^title\s*[:：]\s*(?=\[?(?:spark\s*program|ckb\s*eco\s*fund))/i,'');
  const labels=/\[\s*(?:spark\s*program|ckb\s*eco\s*fund)(?:\s*(?:proposal|申请|提案))?\s*\]\s*(?:[|｜:：–—-]\s*)?|(?:spark\s*program|ckb\s*eco\s*fund)(?:\s*(?:proposal|申请|提案))?\s*[|｜:：–—-]\s*/gi;
  let start=0,damaged=false;
  for(const label of value.matchAll(labels)){
    const fragment=value.slice(start,label.index),end=label.index+label[0].length;
    if(fragment&&value.slice(end,end+fragment.length).toLowerCase()!==fragment.toLowerCase())break;
    if(fragment||start)damaged=true;
    start=end;
  }
  const name=value.slice(start).split(/[:：|｜–—]|\s+-\s+/)[0].trim();
  return {name,damaged};
}
function replyDisplayTitle(raw){
  const {name,damaged}=replyTitleParts(raw);
  return damaged&&name?name:raw;
}
function trackingShortTitle(raw){
  const plain=String(raw||'').replace(/\[([^\]]+)\]\([^)]*\)/g,'$1');
  let value=replyTitleParts(plain).name.replace(/^\[([^\]]+)\]\s*/,'$1 ').trim();
  value=value.replace(/^(?:spark\s*program|ckb\s*eco\s*fund)\s*proposal\s+/i,'');
  if(/^(?:(?:spark\s*program|ckb\s*eco\s*fund)(?:\s*(?:proposal|申请|提案))?|proposal)$/i.test(value))value='';
  return value.length>32?value.slice(0,31)+'…':value||'未命名项目';
}
function trackingProposalLink(row){const url=row.proposal_url||'',full=`#${row.topic_id||'—'} ${row.name||'未命名'}`,short=`#${row.topic_id||'—'} ${trackingShortTitle(row.name)}`;return /^https?:\/\//i.test(url)?`<a class="tracking-proposal" href="${esc(url)}" title="${esc(full)}" aria-label="${esc(full)}" target="_blank" rel="noreferrer">${esc(short)}</a>`:`<span class="tracking-proposal" title="${esc(full)}">${esc(short)}</span>`}
function trackingApproved(row){
  const amounts=new Set();
  for(const group of state.weeks||[])for(const r of group.rows||[]){
    if(String(r.topic_id)!==String(row.topic_id)||r.past_round||!['host','manual'].includes(r.source)||
       !['通过','有条件通过'].includes(r.decision)||r.status==='待核对'||r.phase==='in_progress')continue;
    if(row.review?.round>1&&String(r.round)!==String(row.review.round))continue;
    if(r.budget)amounts.add(String(r.budget).trim());
  }
  return amounts.size===1?[...amounts][0]:amounts.size?'金额待核':'';
}
const fundingFields={
  approved:{label:'批准',units:['USD','CKB']},
  paid:{label:'已发放',units:['CKB','USD','%']}
};
function hasTrackingFunding(row,status=trackingCategory(row)){
  return !!row.funding&&['In-Progress','Completion','Closure'].includes(status);
}
function paidOnly(status){
  return status==='Completion'||status==='Closure';
}
function fundingRound(row){
  const id=row.funding?.round_id;
  return typeof id==='string'&&/^[1-9]\d{0,17}$/.test(id)?id:'';
}
function canEditFunding(row){
  const {paid,applicable,reset_only}=row.funding||{};
  if(reset_only&&!paid?.manual)return false;
  // Never coerce a historical token or a mixed payout to the editor's default CKB.
  if(!reset_only&&(applicable===false||(paid?.unit&&!fundingFields.paid.units.includes(paid.unit))
      ||paid?.assets?.length>1))return false;
  return !isGuest()&&['operator','administrator'].includes(state.session?.role)&&canReviewTracking(row)
    &&row.funding?.editable===true&&!!row.funding.version;
}
function fundingDisplay(row){
  // A display-only projection. Never export edit tokens or use a fallback as a manual value.
  const result={}, closed=paidOnly(trackingCategory(row));
  for(const key of closed?['paid']:Object.keys(fundingFields)){
    const field=row.funding[key]||{};
    let {display='',source='',extra='',manual=false,conflict=false}=field;
    if(!display&&String(field.value??'')!=='')display=[field.value,field.unit].filter(v=>v!=null).join(' ').trim();
    if(key==='approved'&&!display&&!conflict){
      const decision=trackingApproved(row);
      if(decision){
        source='立项决议';
        if(decision==='金额待核')conflict=true;
        else display=decision;
      }
    }
    result[key]={display,extra:closed?'':extra,source,manual,conflict};
  }
  if(closed){
    const {paid,applicable}=row.funding;
    if(fundingRound(row))result.round_id=fundingRound(row);
    if(applicable===false&&!paid?.manual)result.paid.display='不适用';
    if(Array.isArray(paid?.assets)&&!paid.manual)
      result.paid.assets=paid.assets.map(({value,unit})=>({value,unit}));
    return result;
  }
  if(['fund_allocations.amount','ongoing_projects.total_funding'].includes(row.proposed_amount_source))
    result.proposed=String(row.proposed_amount??'');
  if(row.actual_amount_source==='completed_projects.funding_amount')result.settled=String(row.actual_amount??'');
  return result;
}
function fundingValue(key,item){
  if(key==='paid'&&item.display==='不适用')return '<span class="funding-line">未见立项 · 不适用</span>';
  return `<span class="funding-line">${fundingFields[key].label} ${esc(item.display||'待核')}${
    item.manual?' <span class="funding-manual">手填</span>':''}${
    item.conflict&&item.display?' <span class="tracking-alert">待核</span>':''}</span>${
    item.extra?`<span class="funding-extra">${esc(item.extra)}</span>`:''}`;
}
function fundingButton(row){
  const {approved,paid,proposed,settled,round_id}=fundingDisplay(row);
  return `<button type="button" class="funding-open" aria-haspopup="dialog">
    ${approved?fundingValue('approved',approved):''}${proposed&&!approved?.display?`<span class="funding-extra">拟资助 ${esc(proposed)}</span>`:''}
    ${fundingValue('paid',paid)}${settled?`<span class="funding-extra">结项表 ${esc(settled)}</span>`:''}
    ${round_id&&round_id!==String(row.topic_id)?`<span class="funding-extra">与 #${round_id} 同一轮</span>`:''}
    <span class="funding-action">${canEditFunding(row)?'核对 / 编辑':'查看来源'} ›</span></button>`;
}
function fundingReference(row,{topic_id=row.topic_id,floor},label){
  if(!(typeof topic_id==='string'||Number.isSafeInteger(topic_id))||
     !(typeof floor==='string'||Number.isSafeInteger(floor)))return '';
  if(!/^[1-9]\d{0,17}$/.test(topic_id)||!/^[1-9]\d{0,8}$/.test(floor))return '';
  const prefix=String(topic_id)===String(row.topic_id)?'':'#'+topic_id+' · ';
  return trackingLink(`https://talk.nervos.org/t/${topic_id}/${floor}`,`${label} · ${prefix}${floor} 楼 ↗`);
}
function fundingReceipts(row){
  const receipts=row.funding.receipts;
  if(!Array.isArray(receipts)||!receipts.length)return '';
  return `<section class="funding-receipts" aria-label="逐笔核验">
    <h3>逐笔核验</h3>
    <ul>${receipts.map(receipt=>{
      const {tx_hash:hash,status,display,source,chain='ckb'}=receipt;
      const valid=['ckb','ethereum'].includes(chain)&&typeof hash==='string'&&/^0x[0-9a-f]{64}$/.test(hash);
      const result=valid&&['已核','待核','未核验','金额不符','仅核付款端'].includes(status)?status:'未核验';
      const original=fundingReference(row,receipt,'公告');
      const label=source||(result==='已核'?'链上核验':result==='金额不符'?'公告与链上对照':original?'公告记录':'交易记录');
      const [explorer,base]=chain==='ethereum'?['Etherscan','https://etherscan.io/tx/']:
        ['CKB 浏览器','https://explorer.nervos.org/en/transaction/'];
      const transaction=valid?
        trackingLink(base+hash,`${explorer} · ${hash.slice(0,10)}…${hash.slice(-8)} ↗`):'无有效交易哈希';
      return `<li>
        <div><strong data-result="${result}">${result}</strong> ${esc(label)} · ${esc(display||'金额待核')}</div>
        <div class="muted">${[original,transaction].filter(Boolean).join(' · ')}</div>
      </li>`;
    }).join('')}</ul>
  </section>`;
}
let fundingEditor=null;
function closeFunding(){
  fundingEditor=null;
  $('#trackingFunding').close();
  $('#fundingBody').replaceChildren();
  $('#fundingTitle').textContent=$('#fundingError').textContent='';
  $('#fundingSave').hidden=true;
  $('#fundingForm').onsubmit=$('#fundingForm').oninput=null;
}
function fundingScaled(value){
  // Compare like units exactly, down to a shannon, without rounding via Number.
  const [whole,decimal='']=value.split('.');
  return BigInt(whole+decimal.padEnd(8,'0'));
}
function openFunding(row,{readOnly=false}={}){
  if(isGuest()||trackingBusy||fundingEditor||!hasTrackingFunding(row))return;
  const dialog=$('#trackingFunding'),form=$('#fundingForm'),error=$('#fundingError');
  const editable=!readOnly&&canEditFunding(row), view=fundingDisplay(row), {version,notes=[],references=[]}=row.funding;
  const closed=paidOnly(trackingCategory(row)), resetOnly=!!row.funding.reset_only;
  const sourceName=state.config?.notion_enabled===false?'历史 Notion':'Notion';
  const fields=Object.entries(fundingFields).filter(([key])=>view[key]);
  const editor=fundingEditor={session:state.session,csrf,dirty:false};
  const inputs=[];
  const links=references.map(ref=>fundingReference(row,ref,ref.label)).filter(Boolean);
  const hint=!editable?'只读 · 可查看金额及来源。':resetOnly?'可撤销原手填值，恢复历史发放记录。':
    '只保存改动的项，手填后可恢复自动读取。此处只修改跟踪记录，不会发起付款。';
  $('#fundingTitle').textContent=`资金核对 · #${row.topic_id} ${trackingShortTitle(row.name)}`;
  $('#fundingBody').innerHTML=`
    <p class="muted">${hint}待核表示信息不足或有分歧，0 表示已记录为零。</p>
    ${fields.map(([key,{label,units}])=>`
      <section class="funding-item">
        <strong>${fundingValue(key,view[key])}</strong>
        <div class="muted">来源 · ${esc(view[key].source||'暂无依据')}</div>
        ${editable&&!resetOnly?`<div class="funding-inputs">
          <label>${key==='approved'?'批准金额':'已发放金额或比例'}<input name="${key}" inputmode="decimal" placeholder="未核实可留空"></label>
          <label>${label}单位<select name="${key}Unit">${units.map(u=>`<option>${u}</option>`).join('')}</select></label>
        </div>`:''}
        ${editable&&view[key].manual?`<label class="funding-reset"><input type="checkbox" name="${key}Reset">恢复自动读取「${label}」</label>`:''}
      </section>`).join('')}
    ${fundingReceipts(row)}
    ${closed||state.config?.notion_enabled===false&&!view.proposed&&!view.settled?'':`<p class="muted">${sourceName} 金额仅供比对，不计入批准或已发放金额。</p>`}
    ${view.proposed?`<p>${sourceName} 拟资助 · ${esc(view.proposed)}</p>`:''}
    ${view.settled?`<p>${sourceName} 结项表 · ${esc(view.settled)}</p>`:''}
    ${notes.map(note=>`<p class="muted">${esc(note)}</p>`).join('')}
    ${links.length?`<p>${links.join(' · ')}</p>`:''}`;
  $('#fundingSave').hidden=!editable;
  $('#fundingSave').textContent='保存修改';
  $('#fundingSave').disabled=true;
  $('#fundingCancel').disabled=false;
  $('#fundingCancel').textContent=editable?'取消':'关闭';
  $('#fundingCancel').onclick=closeFunding;
  dialog.oncancel=e=>{e.preventDefault();if(!trackingBusy)closeFunding()};
  for(const [key,{label,units}] of fields){
    if(!editable||resetOnly)break;
    const field=row.funding[key]||{}, input=form.elements[key], select=form.elements[key+'Unit'];
    const original=String(field.value??''), unit=units.includes(field.unit)?field.unit:units[0];
    input.value=original;
    if(original)input.placeholder='请输入数值';
    select.value=unit;
    inputs.push({key,label,units,input,select,original,unit,reset:form.elements[key+'Reset']});
  }
  function readChanges(){
    const changes={},values={};
    error.textContent='';
    if(resetOnly)return form.elements.paidReset?.checked?{paid:null}:{};
    for(const {key,label,units,input,select,original,unit,reset} of inputs){
      input.disabled=select.disabled=!!reset?.checked;
      if(reset?.checked){changes[key]=null;continue}
      const value=input.value.trim(), next=select.value;
      if(value)values[key]={value,unit:next};
      if(value===original&&(!value||next===unit))continue;
      if(!value&&reset){
        error.textContent=`要撤销「${label}」的手填金额，请勾选恢复自动读取。`;
        return null;
      }
      const places=next==='CKB'?8:2,digits=next==='CKB'?21:9;
      const [whole,fraction='']=value.split('.');
      if(!units.includes(next)||!/^\d+(?:\.\d+)?$/.test(value)||whole.length>digits||fraction.length>places||
         (next==='%'&&Number(value)>100)){
        error.textContent=`${label}请填写非负数，最多 ${places} 位小数。${next==='%'?'百分比不能大于 100%。':`整数部分最多 ${digits} 位。`}`;
        return null;
      }
      changes[key]=values[key];
    }
    const {approved,paid}=values;
    if(approved&&paid&&approved.unit===paid.unit&&fundingScaled(paid.value)>fundingScaled(approved.value)){
      error.textContent='单位相同时，已发放金额不能超过批准金额。';
      return null;
    }
    return changes;
  }
  let stale=false;
  function currentSession(){
    if(editor!==fundingEditor)return false;
    if(!isGuest()&&state.session===editor.session&&csrf===editor.csrf)return true;
    closeFunding();
    return false;
  }
  form.oninput=()=>{
    if(stale||trackingBusy)return;
    const changes=readChanges();
    editor.dirty=!changes||Object.keys(changes).length>0;
    $('#fundingSave').disabled=!changes||!editor.dirty;
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(!editable||trackingBusy||stale||!dialog.open||!currentSession())return;
    const current=state.project_tracking?.projects?.find(r=>r.topic_id===row.topic_id);
    if(!current||!hasTrackingFunding(current)||!canEditFunding(current)||current.funding.version!==version||
       !!current.funding.reset_only!==resetOnly||paidOnly(trackingCategory(current))!==closed){
      if(current&&canEditFunding(current)&&current.funding?.version!==version){
        stale=true;$('#fundingSave').disabled=true;
        error.textContent='金额已变化，本次修改未保存。请保留输入，关闭后重新核对。';
        return;
      }
      closeFunding();
      toast('身份、权限或金额已变化，请刷新后重新核对。',true);
      return;
    }
    const changes=readChanges();
    if(!changes||!Object.keys(changes).length)return;
    trackingLock(true);
    $('#fundingSave').textContent='正在保存…';
    for(const control of form.elements)control.disabled=true;
    try{
      const data=await api('/api/project-tracking/funding',{method:'POST',
        body:JSON.stringify({topic_id:row.topic_id,version,changes})},false);
      if(!currentSession())return;
      state.project_tracking=data;
      closeFunding();
      renderProjectTracking();
      if($('#trackingDetail').open){
        const updated=data.projects.find(r=>r.topic_id===row.topic_id);
        if(updated)openTrackingDetail(updated,'已保存资金核对。');
        else $('#trackingDetail').close();
      }
      toast('已保存资金核对。');
    }catch(e){
      if(!currentSession())return;
      stale=e.status===409||e.status===403;
      $('#fundingSave').textContent='保存修改';
      error.textContent=stale?'金额或权限已变化，本次修改未保存。请关闭后刷新数据，再重新核对。':e.message;
      if(!stale){
        for(const control of form.elements)control.disabled=false;
        for(const {input,select,reset} of inputs)input.disabled=select.disabled=!!reset?.checked;
      }
      $('#fundingCancel').disabled=false;
    }finally{trackingLock(false)}
  };
  dialog.showModal();
  dialog.scrollTop=0;
}
function trackingAmounts(row,status){
  if(hasTrackingFunding(row,status))return fundingButton(row);
  if(paidOnly(status))return '已发放 待核';
  if(['Rejection','申请人有话说'].includes(status))return '';
  if(['Pre-review','Submitted','Pending'].includes(status))return '申请 '+esc(row.proposal_budget||'—');
  if(row.funding)return '';
  const approved=trackingApproved(row);
  const allocated=['fund_allocations.amount','ongoing_projects.total_funding'].includes(row.proposed_amount_source);
  const budget=approved?'批准 '+esc(approved):allocated?'拟资助 '+esc(row.proposed_amount??'—'):'批准 —';
  const paid=status==='In-Progress'&&row.actual_amount_source==='ongoing_projects.distributed';
  const amount=paid?row.actual_amount:'';
  return budget+'<small>已发放 '+esc(amount===''||amount==null?'—':amount)+'</small>';
}
function agreementExport(agreement){
  if(!agreement)return undefined;
  const {status,status_label,original,timezone,beijing,first_due,notice}=agreement;
  const {last_update,due,grace_days,remind_at,note,as_of,period}=agreement.simulation||{};
  const evidence=(agreement.evidence||[]).map(({post_number,label,summary,selected})=>({post_number,label,summary,selected}));
  return {status,status_label,original,timezone,beijing,first_due,notice,evidence,
    simulation:{last_update,due,grace_days,remind_at,note,as_of,period}};
}
const agreementActions={confirm:'确认约定',defer:'暂缓核对',undo:'撤销核对'};
function renderTrackingAgreement(row,expanded){
  const agreement=row.update_agreement, review=row.agreement_review;
  const details=document.createElement('details'), summary=document.createElement('summary');
  summary.textContent=['更新约定',agreement.status_label,agreement.beijing||agreement.original||agreement.first_due]
    .filter(Boolean).join(' · ');
  details.append(summary);
  details.open=expanded;
  $('#trackingAgreement').append(details);
  const card=globalThis.MinutesTable?.agreementCard(agreement,row.topic_id);
  if(card)details.append(card);
  if(!canReviewTracking(row)||!review?.version)return;
  const form=$('#agreementEditor').content.firstElementChild.cloneNode(true);
  const values=review.values||{}, inputs=form.elements;
  if(trackingValidDate(row.proposal_date))inputs.first_due.min=row.proposal_date;
  inputs.first_due.max='2100-12-31';
  for(const name of ['weekday','first_due','timing','time','timezone']){
    if(values[name])inputs[name].value=values[name];
  }
  function updateClock(){
    inputs.time.disabled=inputs.timing.value==='day';
    inputs.time.required=!inputs.time.disabled;
    if(inputs.time.disabled)inputs.time.value='';
  }
  inputs.timing.onchange=updateClock;
  updateClock();
  const floors=form.querySelector('.agreement-floors');
  const numbers=new Set((agreement.evidence||[]).map(item=>item.post_number)
    .filter(n=>/^[1-9]\d*$/.test(String(n))&&Number.isSafeInteger(Number(n))).map(Number));
  for(const number of numbers){
    const label=document.createElement('label'), check=document.createElement('input');
    label.className='inline-check';
    check.type='checkbox';check.name='post_numbers';check.className='check';
    check.value=String(number);
    check.checked=(values.post_numbers||[]).includes(number);
    label.append(check,'#'+number);
    floors.append(label);
  }
  floors.hidden=!numbers.size;
  function checkDates(){
    inputs.weekday.setCustomValidity(!inputs.weekday.value&&!inputs.first_due.value?'请选择每周更新日或填写首次更新日期':'');
  }
  inputs.weekday.onchange=inputs.first_due.oninput=checkDates;
  checkDates();
  form.onsubmit=e=>{
    e.preventDefault();
    const data=new FormData(form);
    confirmAgreement(row,'confirm',{
      weekday:data.get('weekday'),first_due:data.get('first_due'),timezone:data.get('timezone').trim(),
      timing:data.get('timing'),time:data.get('time')||'',post_numbers:data.getAll('post_numbers').map(Number)
    });
  };
  form.querySelector('.agreement-defer').onclick=()=>confirmAgreement(row,'defer');
  details.append(form);
  if(!review.history?.length)return;
  const history=document.createElement('details'), title=document.createElement('summary');
  title.textContent=`约定核对记录 · ${review.history.length} 次`;
  history.append(title);
  const list=document.createElement('ol');
  for(const entry of review.history){
    const li=document.createElement('li'), caption=document.createElement('small');
    li.textContent=`${agreementActions[entry.action]||'复核'} · ${entry.before||'未约定'} → ${entry.after||'未约定'} `;
    if(entry.can_undo){
      const button=document.createElement('button');
      button.type='button';
      button.textContent='撤销';
      button.onclick=()=>confirmAgreement(row,'undo',null,entry);
      li.append(button);
    }
    caption.textContent=[entry.user,trackingWhen(entry.at),entry.reason].filter(Boolean).join(' · ');
    li.append(caption);
    list.append(li);
  }
  history.append(list);
  details.append(history);
}
function agreementSummary(values){
  const timing={day:'',by:'截至',at:'约定时刻',around:'大约'}[values.timing];
  return [values.weekday&&'每'+values.weekday,values.first_due&&'首报 '+values.first_due,
    values.time&&timing+' '+values.time,values.timezone||'时区未注明',
    values.post_numbers.length?values.post_numbers.map(n=>'#'+n).join('、'):'人工填写'].filter(Boolean).join(' · ');
}
function confirmAgreement(row,action,values,entry){
  if(!canReviewTracking(row)||trackingBusy)return;
  const dialog=$('#agreementConfirm'), form=$('#agreementForm'), reason=$('#agreementReason');
  const error=$('#agreementError'), save=$('#agreementSave'), cancel=$('#agreementCancel');
  form.reset();
  error.textContent='';
  save.disabled=cancel.disabled=false;
  reason.required=action!=='undo';
  $('#agreementReasonHint').textContent=reason.required?'（必填）':'（选填）';
  $('#agreementTitle').textContent=agreementActions[action];
  const outcome=action==='confirm'?agreementSummary(values):
    entry?`撤销 ${entry.user} 的核对，恢复为 ${entry.before||'未约定'}`:'暂缓这条约定，留待后续核对。';
  const current=row.update_agreement;
  $('#agreementSummary').textContent=`#${row.topic_id} ${row.name||'未命名项目'}\n当前 · ${current.original||current.status_label||'未约定'}\n本次 · ${outcome}\n仅保存约定核对结果，不修改执行跟进设置或发送提醒。`;
  save.textContent=action==='confirm'?'确认保存':action==='undo'?'确认撤销':'确认暂缓';
  dialog.oncancel=e=>{if(trackingBusy)e.preventDefault()};
  form.onsubmit=async e=>{
    e.preventDefault();
    if(trackingBusy||save.disabled||!canReviewTracking(row))return;
    if(reason.required&&!reason.value.trim()){error.textContent='请填写核对依据';return}
    const payload={topic_id:String(row.topic_id),version:row.agreement_review.version,action,reason:reason.value.trim()};
    if(values)payload.values=values;
    if(entry)payload.history_id=entry.id;
    trackingLock(true);
    save.disabled=cancel.disabled=true;
    error.textContent='';
    try{
      const data=await api('/api/project-tracking/agreement',{method:'POST',body:JSON.stringify(payload)},false);
      if(isGuest())return;
      state.project_tracking=data;
      dialog.close();
      renderProjectTracking();
      const fresh=data.projects.find(item=>String(item.topic_id)===payload.topic_id);
      if(fresh){
        openTrackingDetail(fresh,`${agreementActions[action]} · 已保存`,true);
        if(miDetailBody.dataset.quick==='true'){
          globalThis.MinutesTable?.refreshAgreement?.(miDetailBody,fresh.update_agreement,payload.topic_id);
        }
      }else $('#trackingDetail').close();
    }catch(errorResponse){
      const stale=[403,409].includes(errorResponse.status);
      error.textContent=errorResponse.message+(stale?' 请关闭窗口，重新载入最新项目再核对。':'');
      save.disabled=stale;
    }finally{
      cancel.disabled=false;
      trackingLock(false);
    }
  };
  dialog.onclose=()=>{
    if(dialog.open)return;
    form.reset();
    form.onsubmit=null;
    $('#agreementSummary').textContent='';
  };
  dialog.showModal();
}
function trackingUpdates(row){
  const a=row.update_agreement, review=row.agreement_review;
  const locked=review?.locked??(review?.history?.length>0&&review.history[0].action!=='undo');
  const summary=a?`<button class="agreement-open${a.status==='conflict'?' flagged':''}" aria-haspopup="dialog" title="展开更新约定、原帖与提醒模拟">
      <span>${esc(a.beijing||a.original||a.first_due||'查看更新约定')} ›</span>
      <small>${esc(a.status_label||'待核对')}${!a.beijing&&a.original?' · 原约定':''}</small>
    </button>`:'';
  if(a&&(locked||!review||!canReviewTracking(row)||!row.update_schedule?.length))return summary;
  const schedule=row.update_schedule?.length?row.update_schedule:[{text:row.update_channels||'',weekday:''}];
  const days=['周一','周二','周三','周四','周五','周六','周日'];
  return summary+schedule.map((item,index)=>`<div class="legacy-weekday" title="旧表星期按北京时间记录，不能替代更新约定核对">${esc(item.text||'旧表')} · 北京
    <select class="tracking-weekday" data-topic="${esc(row.topic_id)}" data-index="${index}" aria-label="旧表约定更新星期（北京时间）"
      ${canEditTracking()?'':'disabled'}>
      <option value="" ${item.weekday?'':'selected'}>未约定星期</option>
      ${days.map(day=>`<option ${item.weekday===day?'selected':''}>${day}</option>`).join('')}
    </select></div>`).join('');
}
function trackingProposalStamp(row){return row.proposal_created_at||(state.timeline||[]).find(post=>String(post.id)===String(row.topic_id))?.created_at||row.proposal_date||''}
function trackingProposalDate(row){return row.proposal_date||(state.timeline||[]).find(post=>String(post.id)===String(row.topic_id))?.created_at?.slice(0,10)||''}
const trackingActions={accept:'接受建议',keep:'保留原值',defer:'暂缓',manual:'手动填写',undo:'撤销'};
const trackingLabels={pending:'待核对',deferred:'已暂缓',accepted:'已接受',kept:'已保留',manual:'人工填写',verified:'已核实',unknown:'依据不足'};
const trackingTime=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
function trackingWhen(value){
  return value&&Number.isFinite(Date.parse(value))?trackingTime.format(new Date(value)):'暂无记录';
}
function canEditTracking(){
  return ['operator','approver','administrator'].includes(state.session?.role);
}
function canReviewTracking(row){
  return canEditTracking()&&state.project_tracking?.can_review===true&&row?.current_status!=='申请人有话说'
    &&!trackingStageCheck(row)?.related;
}
function trackingDifferences(row){
  const review=row.review, fields=review?.fields||[];
  const pending=fields.filter(f=>f.status==='pending').length;
  const deferred=fields.filter(f=>f.status==='deferred').length;
  const agreement=row.update_agreement?.status;
  return {pending,deferred,issues:review?.issues?.length||pending||deferred||agreement==='conflict'||!!trackingStageCheck(row)?.needs_review,
    history:review?.history?.length||row.agreement_review?.history?.length,
    agreement:agreement&&agreement!=='confirmed',agreementConflict:agreement==='conflict'};
}
function trackingRowsFiltered(){
  const q=$('#trackingSearch').value.trim().toLowerCase(), exact=/^#(\d+)$/.exec(q)?.[1];
  const status=$('#trackingStatus').value, filter=$('#trackingDifference').value;
  return (state.project_tracking?.projects||[]).filter(row=>
    (!status||trackingCategory(row)===status)&&
    (!filter||trackingDifferences(row)[filter])&&
    (!q||(exact?String(row.topic_id)===exact:[row.name,row.applicant,row.topic_id,...(row.tags||[])].join(' ').toLowerCase().includes(q)))
  ).sort((a,b)=>trackingProposalStamp(b).localeCompare(trackingProposalStamp(a))||
    String(b.topic_id||'').localeCompare(String(a.topic_id||'')));
}
function trackingSummary(rows,total){
  const summary=[`${rows.length} / ${total} 个主题`];
  for(const status of ['Completion','Closure']){
    const matching=rows.filter(row=>trackingCategory(row)===status);
    if(!matching.length)continue;
    const groups=new Set(matching.map(row=>{
      const id=fundingRound(row)||row.historical?.group_id;
      return typeof id==='string'&&id.trim()?'group:'+id.trim():'topic:'+row.topic_id;
    }));
    summary.push(status==='Completion'?`已结项 ${matching.length} 个主题，去重后 ${groups.size} 个项目`:
      `已关停 ${matching.length} 个主题，去重后 ${groups.size} 轮申请`);
  }
  summary.push(`${rows.filter(r=>trackingDifferences(r).issues).length} 条有差异`);
  return summary.join(' · ');
}
function historicalEvent(history){
  if(!history?.event_label)return '';
  return [history.event_label,trackingValidDate(history.event_date)&&history.event_date].filter(Boolean).join(' · ');
}
function trackingHistorical(row){
  const h=row.historical;
  if(!h)return '';
  const facts=[h.kind,historicalEvent(h)].filter(Boolean).map(esc);
  if(typeof h.evidence_url==='string'&&/^https:\/\/talk\.nervos\.org\/t\/(?:[a-z0-9_-]+\/)?[1-9]\d{0,17}(?:\/[1-9]\d{0,8})?\/?$/i.test(h.evidence_url))
    facts.push(trackingLink(h.evidence_url,'查看原帖依据 ↗'));
  const ids=new Set((Array.isArray(h.related_ids)?h.related_ids:[]).filter(id=>
    typeof id==='string'&&/^[1-9]\d{0,17}$/.test(id)&&id!==String(row.topic_id)));
  const related=[...ids].map(id=>trackingLink('https://talk.nervos.org/t/'+id,'#'+id));
  if(!facts.length&&!related.length&&!h.note)return '';
  return `<div class="tracking-evidence tracking-historical">
    <b>历史核对</b> ${facts.join(' · ')}
    ${h.note?`<small>${esc(h.note)}</small>`:''}
    ${related.length?`<small>同一项目的其他主题 · ${related.join(' · ')}</small>`:''}
  </div>`;
}
function trackingRow(row){
  const status=trackingCategory(row), decision=trackingDecisionLabel(row);
  const stageNotice=trackingStageNotice(row);
  const event=historicalEvent(row.historical);
  const {pending,deferred,issues,history}=trackingDifferences(row);
  const label=pending?`待核对 ${pending}`:deferred?`暂缓 ${deferred}`:issues?'查看差异':history?'已复核':'查看详情';
  const dates=['start_date','planned_completion','actual_completion'].map(field=>
    `<td data-field="${field}">${trackingDateCell(row,field,status)}</td>`).join('');
  return `<tr data-topic="${esc(row.topic_id)}">
    <td>${trackingProposalLink(row)}<small>${esc([row.historical?.kind,row.applicant||'—'].filter(Boolean).join(' · '))}</small></td>
    <td><button class="tracking-open${issues?' flagged':''}" aria-haspopup="dialog"
      aria-label="${esc(label)} · #${esc(row.topic_id)}" title="展开核对依据、阶段与复核记录">${esc(label)} ›</button></td>
    ${dates}
    <td class="tracking-schedule">${status==='In-Progress'?trackingUpdates(row):''}</td>
    <td>${tag(status)}<small>${decision?'上会 · '+esc(decision):status==='申请人有话说'?'关联 '+esc(relatedPostTarget(row.topic_id)||row.related_status||'未指定状态'):''}</small>
      ${stageNotice?`<small class="tracking-alert">${esc(stageNotice)}</small>`:''}
      ${event?`<small>${esc(event)}</small>`:''}</td>
    <td>${esc(row.last_activity||'—')}<small>${esc(trackingProposalDate(row)||'—')}</small></td>
    <td class="tracking-money">${trackingAmounts(row,status)}</td>
    <td>${trackingLink(row.repository_url,'仓库 ↗')}<small>${trackingLink(row.demo_url,'Demo ↗')}</small></td>
  </tr>`;
}
let trackingBusy=false;
function renderProjectTracking(){
  const data=state.project_tracking||{}, all=data.projects||[], rows=trackingRowsFiltered();
  const status=$('#trackingStatus').value;
  const table=$('#timelineTrackingPane .tracking-table');
  const moneyHeader=table.querySelector('th.tracking-money');
  moneyHeader.textContent=paidOnly(status)?'已发放':status==='In-Progress'?'已批准 / 已发放':
    ['Submitted','Pre-review','Pending'].includes(status)?'申请金额':'资金';
  moneyHeader.title=paidOnly(status)?'同一轮申请共享发放记录。点击查看付款来源。待核不等于零。':
    '点击金额查看公告和链上核验结果，或手动核对。待核不等于零。';
  table.classList.toggle('hide-schedule',!!status&&status!=='In-Progress');
  table.classList.toggle('hide-money',['申请人有话说','Rejection'].includes(status));
  const errors=data.refresh_errors?.length||0;
  $('#trackingStatusText').textContent=trackingSummary(rows,all.length);
  $('#trackingMode').textContent=canReviewTracking()?'预览不改数据，复核需逐项确认':'日期只读 · 可查看来源和差异';
  const scope={all:'全部项目',active:'在跑项目',one:'单帖'}[data.forum_refresh_scope];
  $('#trackingSync').innerHTML=`<span>论坛最近成功更新${scope?'（'+esc(scope)+'）':''} ${trackingWhen(data.forum_refreshed_at)}</span>
    ${state.config?.notion_enabled===false?
      (data.funding_synced_at?`<span>历史 Notion 快照 ${trackingWhen(data.funding_synced_at)}</span>`:''):
      `<span>Notion 对照更新 ${trackingWhen(data.funding_synced_at)}</span>`}
    <span>人工复核 ${trackingWhen(data.last_reviewed_at)}</span><span>北京时间</span>
    ${errors?`<span class="tracking-alert">上次刷新有 ${errors} 个帖子读取失败</span>`:''}`;
  const exact=/^#(\d+)$/.exec($('#trackingSearch').value.trim())?.[1];
  const missing=exact&&!all.some(row=>String(row.topic_id)===exact);
  const add=missing&&canEditTracking()?`<button id="trackingAddTopic" data-topic="${exact}">抓取并收录 #${exact}</button>`:'';
  $('#trackingRows').innerHTML=rows.map(trackingRow).join('')||`<tr><td colspan="10">
    ${empty(missing?'该帖子尚未收录':'未找到项目，请调整筛选条件')}${add}</td></tr>`;
  $('#openTrackingTools').hidden=!canEditTracking();
  trackingLock(trackingBusy);
}
function trackingLock(busy){
  trackingBusy=busy;
  $('#exportTracking').disabled=busy||!$('#trackingRows tr[data-topic]');
  $$('#trackingTools button[type=button],#openTrackingTools,#previewTracking,#trackingAddTopic,#confirmImportTracking,.tracking-open,.agreement-open,.funding-open')
    .forEach(button=>button.disabled=busy);
  $$('.tracking-weekday').forEach(select=>select.disabled=busy||!canEditTracking());
}
async function trackingRequest(path,options,success){
  if(trackingBusy||isGuest())return;
  trackingLock(true);
  try{
    const data=await api('/api/project-tracking/'+path,options,false);
    if(isGuest())return;
    state.project_tracking=data;
    success(data);
    renderProjectTracking();
  }catch(e){
    renderProjectTracking();
    toast(e.message,true);
  }finally{trackingLock(false)}
}
function previewTracking(){
  $('#trackingStatusText').textContent='正在读取全部项目…';
  return trackingRequest('preview',{},()=>{
    for(const id of ['trackingStatus','trackingSearch','trackingDifference'])$('#'+id).value='';
    toast('已载入全部项目，可筛选差异。没有修改项目记录。');
  });
}
function trackingTalkTags(row){
  const post=(state.timeline||[]).find(p=>String(p.id)===String(row.topic_id));
  return post?.tags||row.tags||[];
}
function visibleTrackingSignals(row){
  const signals=row.review?.signals;
  return paidOnly(trackingCategory(row))?signals?.filter(s=>s.kind!=='grant'):signals;
}
function exportTracking(){
  if(isGuest())return;
  const projects=trackingRowsFiltered();
  if(!projects.length)return;
  const {forum_refreshed_at,funding_synced_at,last_reviewed_at}=state.project_tracking;
  const report={exported_at:new Date().toISOString(),forum_refreshed_at,funding_synced_at,last_reviewed_at,
    classification:$('#trackingStatus').value,difference:$('#trackingDifference').value,
    projects:projects.map(row=>{
      // The preview describes differences only. Omit private review notes and revision tokens.
      const {issues,fields,board_status,last_reviewed_at}=row.review||{};
      const signals=visibleTrackingSignals(row);
      const dates=fields?.map(field=>({...field,evidence:field.evidence?.map(item=>
        ['manual','reviewed'].includes(item.kind)?{kind:item.kind,label:item.label,value:item.value}:item)}));
      return {topic_id:row.topic_id,name:row.name,proposal_url:row.proposal_url,category:trackingCategory(row),
        meeting_decision:trackingDecisionLabel(row),talk_tags:trackingTalkTags(row),
        current_status:row.current_status,update_agreement:agreementExport(row.update_agreement),
        funding:hasTrackingFunding(row)?fundingDisplay(row):undefined,
        review:{issues,fields:dates,signals,board_status,last_reviewed_at}};
    })};
  const blob=new Blob([JSON.stringify(report,null,2)],{type:'application/json'});
  const link=document.createElement('a');
  link.href=URL.createObjectURL(blob);
  link.download='spark-tracking-preview-'+projects.length+'.json';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),1000);
}
function trackingEvidence(items){
  return (items||[]).map(e=>{
    const number=Number(e.post_number);
    const floor=Number.isSafeInteger(number)&&number>0?'#'+number:'';
    const link=/^https?:\/\//i.test(e.url||'')?trackingLink(e.url,floor||'原帖 ↗'):esc(floor);
    const notes=[e.conflict&&'有冲突',e.conditional&&'提议或附条件',e.partial&&'日期不完整'];
    const timing=['schedule','first_due','one_off'].includes(e.kind)?
      [e.weekday,e.time,e.timezone||'时区未注明'].filter(x=>x&&!String(e.value).includes(x)).join(' '):'';
    const warning=notes.filter(Boolean).join(' · ');
    return `<div class="tracking-evidence">${link} ${esc(e.label||e.kind)} <b>${esc(e.value)}</b> ${esc(timing)}
      ${warning?`<span class="tracking-alert">${warning}</span>`:''}
      ${e.summary&&e.summary!==e.value?`<small>${esc(e.summary)}</small>`:''}</div>`;
  }).join('');
}
function trackingCanEnterDate(row,field){
  return field!=='actual_completion'||(row.current_status==='Completion'&&
    (!row.review.board_status||row.review.board_status==='Completion'));
}
function trackingField(row,f){
  const key=f.field, offered=f.candidate!=null;
  const allowDate=trackingCanEnterDate(row,key);
  const actions=[offered&&'accept','keep','defer',(allowDate||f.current)&&'manual'].filter(Boolean);
  const buttons=canReviewTracking(row)?actions.map(action=>
    `<button type="button" data-action="${action}" data-field="${esc(key)}">${action==='manual'&&!allowDate?'手动清空':trackingActions[action]}</button>`).join(''):'';
  return `<article class="tracking-field" data-field="${esc(key)}">
    <div class="tracking-field-head">
      <h3>${esc(f.label)}</h3><small class="tag ${f.status==='pending'?'pending':''}">${esc(trackingLabels[f.status]||'未核对')}</small>
      <span>当前 <b>${esc(f.current||'空白')}</b></span>
      <span>建议 <b>${esc(offered?f.candidate||'清空':'暂无')}</b></span>
    </div>
    <p>${esc(f.reason)}</p>
    ${trackingEvidence(f.evidence)}
    ${f.impact?`<p class="muted">影响 · ${esc(f.impact)}</p>`:''}
    ${buttons?`<div class="tracking-buttons">${buttons}</div>`:''}
  </article>`;
}
function trackingReviewHistory(review){
  const entries=(review.history||[]).map(h=>{
    const label=review.fields.find(f=>f.field===h.field)?.label||h.field;
    const undo=canReviewTracking()&&h.can_undo?`<button data-action="undo" data-field="${esc(h.field)}"
      data-history="${esc(h.id)}">撤销</button>`:'';
    return `<li>${esc(label)} · ${esc(trackingActions[h.action]||h.action)} · ${esc(h.before||'空白')} → ${esc(h.after||'空白')} ${undo}
      <small>第 ${esc(h.round)} 轮 · ${esc(h.user)} · ${trackingWhen(h.at)} ${esc(h.reason)}</small></li>`;
  }).join('');
  const order=(review.history||[]).filter(h=>h.user==='system:timeline-2372'&&h.action==='manual').length>1?
    '<p class="muted">本次历史修正涉及两列。如需恢复原值，请先撤销开工日，再撤销实际结项日。后续编辑或证据变化会锁定旧记录。</p>':'';
  return entries?`<h3>复核记录</h3>${order}<ol>${entries}</ol>`:'';
}
function trackingFundingDetail(row){
  const status=trackingCategory(row);
  if(paidOnly(status))return `<h3>发放记录</h3>${trackingAmounts(row,status)}`;
  const sourceName=state.config?.notion_enabled===false?'历史 Notion':'Notion';
  return `<h3>资金来源对照</h3>
    ${hasTrackingFunding(row)?fundingButton(row):''}
    <p>主帖申请 ${esc(row.proposal_budget||"—")} · 立项决议 ${esc(trackingApproved(row)||"—")}
      · 拟资助 ${esc(row.proposed_amount??"—")} ${esc(row.proposed_amount_source||"")}
      · ${sourceName} 对照 ${esc(row.actual_amount??"—")} ${esc(row.actual_amount_source||"")}</p>
    <p class="muted">${sourceName} 金额仅供核对。${hasTrackingFunding(row)?'点击资金栏可查看公告及逐笔核验结果。':''}百分比按来源保留。</p>`;
}
function openTrackingDetail(row,notice='',focusAgreement=false){
  const signals=visibleTrackingSignals(row);
  const review=row.review||{}, check=trackingStageCheck(row), stageNotice=trackingStageNotice(row);
  const issues=[...new Set([...(review.issues||[]),...(check?.reasons||[])])];
  const tags=trackingTalkTags(row).join(' · ')||'无记录';
  const stages=(row.stages||[]).filter(e=>e.post_number);
  const name=`#${row.topic_id} ${row.name||'未命名项目'}`;
  const dialog=$('#trackingDetail');
  $('#trackingDetailName').textContent=name;
  $('#trackingDetailBody').innerHTML=`
    ${notice?`<p class="tracking-success" role="status">${esc(notice)}</p>`:''}
    <p class="muted">${trackingLink(row.proposal_url,'查看提案 ↗')} · ${esc(row.applicant||'申请人不详')} ·
      ${canReviewTracking(row)?'逐项复核':'只读'} · 第 ${esc(review.round||1)} 轮 · 人工复核 ${trackingWhen(review.last_reviewed_at)}（北京）</p>
    ${stageNotice?`<p class="tracking-alert">${esc(stageNotice)} · 当前展示 ${esc(trackingStageName(check.effective))}</p>`:''}
    <div class="tracking-sources">
      <div>${check?.decision?'正式阶段决议':'上会内部决议'}<strong>${esc(trackingDecisionLabel(row)||'无确认记录')}</strong></div>
      <div>Talk 标签<strong>${esc(tags)}</strong></div>
      <div>看板分类<strong>${esc(check?.board||review.board_status||'无记录')}</strong></div>
      <div>跟踪阶段<strong>${esc(row.current_status||'无记录')}</strong></div>
      <div>历史识别（仅供参考）<strong>${esc(stages.at(-1)?.status||'无楼层依据')}</strong></div>
    </div>
    ${trackingHistorical(row)}
    ${issues.length?`<ul class="tracking-alert">${issues.map(issue=>`<li>${esc(issue)}</li>`).join('')}</ul>`:''}
    <div id="trackingAgreement"></div>
    ${(review.fields||[]).map(f=>trackingField(row,f)).join('')}
    ${signals?.length?`<h3>其他字段对照 · 只读</h3>${trackingEvidence(signals)}`:''}
    ${trackingFundingDetail(row)}
    <h3>帖子阶段历史 · 仅供参考</h3>${trackingHistory(row)}
    ${trackingReviewHistory(review)}`;
  $('#trackingDetailBody').onclick=event=>{
    if(event.target.closest('.funding-open'))return openFunding(row);
    const button=event.target.closest('button[data-action]');
    if(button&&canReviewTracking(row))confirmTrackingAction(row,button.dataset);
  };
  window.SparkLifecycle?.mount($('#trackingDetailBody'),row.topic_id);
  if(row.update_agreement)renderTrackingAgreement(row,focusAgreement);
  if(!dialog.open)dialog.showModal();
  dialog.scrollTop=0;
  if(focusAgreement&&!notice){
    $('#trackingAgreement summary')?.focus({preventScroll:true});
    dialog.scrollTop=$('#trackingAgreement').offsetTop-dialog.querySelector('.panel-head').offsetHeight-10;
  }
}
function confirmTrackingAction(row,{field,action,history}){
  const review=row.review, f=review.fields.find(item=>item.field===field);
  const h=(review.history||[]).find(item=>String(item.id)===history&&item.field===field&&item.can_undo);
  if(!f||!canReviewTracking(row)||!Object.hasOwn(trackingActions,action)||
    (action==='accept'&&f.candidate==null)||(action==='undo'&&!h))return;
  const dialog=$('#trackingConfirm'), form=$('#trackingConfirmForm'), manual=action==='manual';
  const date=$('#trackingManualDate'), clear=$('#trackingClearDate'), reason=$('#trackingReason');
  const next=action==='undo'?h.before:action==='accept'?f.candidate:f.current;
  const button=$('#trackingSubmit'), cancel=$('#trackingCancel'), error=$('#trackingConfirmError');
  form.reset();
  error.textContent='';
  button.disabled=cancel.disabled=false;
  const allowDate=trackingCanEnterDate(row,field);
  const label=manual&&!allowDate?'手动清空':trackingActions[action];
  button.textContent='确认'+label;
  $('#trackingConfirmTitle').textContent=`${label} · ${f.label}`;
  $('#trackingManualWrap').hidden=!manual||!allowDate;
  $('#trackingClearWrap').hidden=!manual||!f.current;
  clear.required=manual&&!allowDate;
  date.max=field==='planned_completion'?'':new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());
  date.value=manual&&trackingValidDate(f.current)?f.current:'';
  function summary(){
    date.disabled=!manual||!allowDate||clear.checked;
    date.required=!date.disabled;
    reason.required=manual||Boolean(f.current&&!next);
    $('#trackingReasonHint').textContent=reason.required?'（必填）':'（选填）';
    const value=manual?(clear.checked||!allowDate?'清空':date.value||'待填写'):next||'空白';
    $('#trackingConfirmSummary').innerHTML=`<p>#${esc(row.topic_id)} ${esc(row.name)}</p>
      <p>${esc(f.label)}　${esc(f.current||'空白')} → <strong>${esc(value)}</strong></p>
      ${h?`<p>撤销 ${esc(h.user)} 的“${esc(trackingActions[h.action])}”记录</p>`:''}
      <p class="muted">仅保存这一个字段的复核结果，并记录操作人、时间与依据。${esc(f.impact)}</p>`;
  }
  summary();
  clear.onchange=date.oninput=summary;
  dialog.oncancel=e=>{if(trackingBusy)e.preventDefault()};
  form.onsubmit=async event=>{
    event.preventDefault();
    if(trackingBusy||!canReviewTracking(row))return;
    if(reason.required&&!reason.value.trim()){error.textContent='请填写依据';return}
    const payload={topic_id:String(row.topic_id),field,version:review.version,action,reason:reason.value.trim()};
    if(manual)payload.value=clear.checked?'':date.value;
    if(h)payload.history_id=h.id;
    trackingLock(true);
    button.disabled=cancel.disabled=true;
    error.textContent='';
    try{
      // A changed login or an older version must never replay a confirmed decision.
      const data=await api('/api/project-tracking/review',{method:'POST',body:JSON.stringify(payload)},false);
      if(isGuest())return;
      state.project_tracking=data;
      dialog.close();
      renderProjectTracking();
      const fresh=data.projects.find(r=>String(r.topic_id)===String(row.topic_id));
      if(fresh)openTrackingDetail(fresh,`${f.label} · ${trackingActions[action]} 已保存`);
      else $('#trackingDetail').close();
    }catch(e){
      const stale=[403,409].includes(e.status);
      error.textContent=e.message+(stale?' 请关闭窗口并重新加载页面，核对最新版本后再操作。':'');
      button.disabled=stale;
    }finally{
      trackingLock(false);
      cancel.disabled=false;
    }
  };
  dialog.showModal();
}
function editTrackingWeekday(select){
  if(!canEditTracking())return;
  const body=JSON.stringify({topic_id:select.dataset.topic,index:Number(select.dataset.index),weekday:select.value});
  return trackingRequest('update-weekday',{method:'POST',body},()=>toast('约定更新星期已保存'));
}
function jumpToTracking(id){
  if(!/^\d+$/.test(String(id||'')))return toast('缺少帖子 Topic ID，无法定位项目',true);
  if(isGuest()||!switchView('timeline'))return;
  const row=(state.project_tracking?.projects||[]).find(r=>String(r.topic_id)===String(id));
  $('#trackingStatus').value=row?trackingCategory(row):'';
  $('#trackingSearch').value=`#${id}`;
  $('#trackingDifference').value='';
  switchTimelineTab('tracking');
  $('#trackingRows tr[data-topic]')?.scrollIntoView({behavior:'smooth',block:'center'});
}
function refreshTrackingTopic(topic_id){
  if(!canEditTracking()||!confirm(`抓取 #${topic_id} 的论坛内容并更新项目跟踪记录？`))return;
  return trackingRequest('refresh-one',{method:'POST',body:JSON.stringify({topic_id})},data=>
    toast(data.refresh_errors?.length?'帖子读取失败，请检查论坛连接':'单帖更新完成',!!data.refresh_errors?.length));
}
function syncTrackingFunding(){
  if(!canEditTracking()||state.config?.notion_enabled===false)return;
  if(!state.config?.notion_configured)return toast('请先配置 Notion Token',true);
  if(!state.project_tracking?.projects?.length)return toast('请先刷新在跑项目',true);
  if(!confirm('更新工作台中的 Notion 对照记录？读入的金额仅供核对，不会覆盖手填金额。'))return;
  $('#trackingStatusText').textContent='正在更新 Notion 对照…';
  return trackingRequest('sync-funding',{method:'POST',body:'{}'},data=>{
    const errors=data.funding_errors||[], conflicts=data.funding_conflicts||[];
    const unmatched=Object.values(data.funding_unmatched||{}).reduce((a,b)=>a+b,0);
    toast(`已更新 ${data.funding_updated||0} 个项目的 Notion 对照，仅供核对`+
      (errors.length?`\n${errors.length} 张表读取失败，原对照记录已保留`:'')+
      (conflicts.length?`\n${conflicts.length} 个金额冲突，原对照记录已保留`:'')+
      (unmatched?`\n${unmatched} 行金额未能安全匹配到跟踪项目`:''),!!(errors.length||conflicts.length));
  });
}
function refreshProjectTracking(scope='active'){
  if(!canEditTracking()||!confirm(scope==='all'?'重新抓取全部帖子并重建项目跟踪历史？':'重新抓取在跑项目并更新工作台记录？'))return;
  $('#trackingStatusText').textContent='逐帖读取阶段变化，可能需要几分钟';
  return trackingRequest('refresh',{method:'POST',body:JSON.stringify({scope})},data=>{
    const count=data.refresh_errors?.length||0;
    toast(`项目跟踪已更新 ${data.projects?.length||0} 个项目`+(count?`\n${count} 个帖子读取失败，可稍后重试`:''),!!count);
  });
}
function confirmImportTracking(){
  const text=$('#importTrackingRaw').value.trim();
  if(!text)return toast('请先粘贴表格内容',true);
  if(!canEditTracking()||!confirm('确认导入表格并更新工作台记录？'))return;
  $('#importTrackingDialog').close();
  return trackingRequest('import-text',{method:'POST',body:JSON.stringify({text})},data=>{
    $('#importTrackingRaw').value='';
    toast(`已导入并匹配 ${data.imported||0} 行`);
  });
}
function importTrackingZip(file){
  if(!file||!canEditTracking()||state.config?.notion_enabled===false)return;
  $('#trackingZipFile').value='';
  $('#trackingTools').close();
  if(!/\.zip$/i.test(file.name)||file.size>50_000_000)return toast('请选择不超过 50 MB 的 Notion ZIP 导出文件',true);
  if(!confirm(`确认导入 ${file.name} 并更新工作台记录？`))return;
  return trackingRequest('import-zip',{method:'POST',body:file,headers:{'Content-Type':'application/zip'}},data=>
    toast(`已从 ZIP 导入并匹配 ${data.imported||0} 行，扫描 ${data.csv_scanned||0} 个 CSV`+
      (data.skipped?.length?`\n${data.skipped.length} 个 CSV 解析失败`:''),!!data.skipped?.length));
}
async function refreshTimelinePosts(){return window.ForumScan.run(true)}


/* ============================== 回复模板 ============================== */
async function loadLiaisonCorpus(sync=false){
  const button=$('#liaisonCorpusSync'),message=$('#liaisonCorpusMessage');
  const role=state?.session?.role;
  button.hidden=!['operator','approver','administrator'].includes(role);
  if(!role||role==='guest'||(sync&&button.hidden)||button.disabled)return;
  button.disabled=true;
  message.textContent=sync?'正在同步 Nervos Talk…':'正在读取索引…';
  try{
    const result=sync?await api('/api/liaison-corpus/sync',{method:'POST',body:'{}'}):await api('/api/liaison-corpus');
    $('#liaisonCorpusCount').textContent=`已索引 ${result.indexed} 个楼层 · 已分析 ${result.analyzed} 条`;
    const messageText=result.message||(result.more?'仍有待同步的回复。':'');
    const updated=result.updated?'最近更新 '+fmtDate(result.updated):'';
    message.textContent=[messageText,updated].filter(Boolean).join(' · ');
    button.textContent=result.more?'继续同步':'同步已发布回复';
  }catch(error){
    message.textContent=(sync?'同步失败':'索引暂不可用')+'，仍可起草。'+error.message;
  }finally{button.disabled=false}
}
$('#liaisonCorpusSync').onclick=()=>loadLiaisonCorpus(true);

let templateEditing=false,templateCreating=false,templateSaving=false,templateGroup='core';
const templateSelections={core:'',other:'',personal:'',archive:''};
const templateTabs={core:'minutesTemplateTab',other:'legacyTemplateTab',personal:'roleTemplateTab',archive:'archiveTemplateTab'};
const AUTO_ROLE_TEMPLATE='__role_auto__';
// Show the committee's decisions, keeping historical route names out of the main view.
const templateScenes={
  '立项 · 通过':['通过','有条件通过'],
  '立项 · 待补材料':['首次待定','再次待定'],
  '立项 · 拒绝':['拒绝'],
  '进展 · 日常回应':['回应问题','肯定与鼓励'],
  '周报互动-轻柔提醒':['首次更新提醒','普通提醒','加强提醒','最终提醒'],
  '里程碑评审':['通过评审','待补充说明','阶段性回复'],
  '打款通知':['首款已发放','后续款项已发放'],
  '结项 · 确认完成':['通过并结项','部分通过并结项'],
  '结项报告模板':['通过并结项','部分通过并结项'],
  '关闭 · 简短通知':['关停项目','关停并部分拨款','关停且不再拨款']
};
function retiredPreReviewTemplate(name,item=state.templates?.[name]){
  return name==='预审反馈'||item?.role_template?.matter==='pre_review'||item?.structure?.kind==='pre_review';
}
function templateSection(item,name){
  if(retiredPreReviewTemplate(name,item)||item.template_group==='archive')return 'archive';
  if(item.role_template)return 'personal';
  return item.template_group||(item.minutes_template?'core':'other');
}
function templateLabel(name,item=state.templates?.[name]){
  return item?.role_template?.title||item?.display_name||name;
}
function templateEntries(group){
  const account=state.session?.draft_identity?.account;
  const entries=Object.entries(state.templates||{}).filter(([name,item])=>
    templateSection(item,name)===group&&(!item.role_template||account&&item.role_template.author===account));
  return group==='core'?entries.sort(([,a],[,b])=>(a.order||0)-(b.order||0)):entries;
}
function templateSelectable(item,batch=false){
  if(!item||templateSection(item)==='archive'||(typeof item.template==='string'&&!item.template.trim()))return false;
  if(item.role_template&&item.role_template.author!==state.session?.draft_identity?.account)return false;
  return (batch?item.can_batch_select:item.can_select)!==false;
}
// Each row may keep or restore its own match, never another row's archived key.
function draftTemplateOptions({row=null,opinions=false}={}){
  const batch=Boolean(row),current=row?.template||'';
  const match=row?.originalTemplate;
  const groups=new Map();
  let selected=false,offerRestore=Boolean(match?.template&&match.template!==current&&!retiredPreReviewTemplate(match.template));
  for(const group of ['core','other','personal']){
    for(const [name,item] of templateEntries(group)){
      if(!templateSelectable(item,batch)||(opinions&&item.structure?.kind!=='reply'))continue;
      const category=group==='core'?item.category||'核心模板':
        group==='personal'?(state.session.draft_identity.name+' 的模板'):'其他与自定义';
      if(!groups.has(category))groups.set(category,[]);
      if(name===current)selected=true;
      if(name===match?.template)offerRestore=false;
      groups.get(category).push('<option value="'+esc(name)+'"'+(name===current?' selected':'')+'>'+
        esc(templateLabel(name,item))+'</option>');
    }
  }
  const original=batch&&!selected?
    '<option selected disabled value="'+esc(current)+'">'+(current?'已匹配 · '+esc(templateLabel(current)):'未匹配')+'</option>':'';
  const restore=offerRestore?'<option value="'+esc(match.template)+'">恢复原匹配 · '+esc(templateLabel(match.template))+'</option>':'';
  return original+restore+Array.from(groups,([category,options])=>
    '<optgroup label="'+esc(category)+'">'+options.join('')+'</optgroup>').join('');
}
function setTemplateGroup(group){
  if(templateSaving||group===templateGroup)return;
  if(templateEditing&&!confirm('放弃未保存的模板修改？'))return;
  if(!templateCreating)templateSelections[templateGroup]=currentTemplate;
  templateGroup=group;currentTemplate=templateSelections[group];
  templateMode(false);renderTemplates();
}
const templateSectionFields={
  format:['templateFormat','正文格式'],
  decision:['templateDecision','本次结论'],reasons:['templateReasons','理由与核查'],
  next_steps:['templateNextSteps','下一步'],closing:['templateClosing','署名']
};
const templateEndingFields={first:'templateEndingFirst',reply:'templateEndingReply',
  follow_up:'templateEndingFollowUp',neutral:'templateEndingNeutral'};
function templateFields(){
  const kind=$('#templateKind').value,isReport=kind==='report';
  const item=state.templates?.[currentTemplate]||{};
  const locked=new Set(item.locked_fields||[]);
  if(item.role_template)locked.add('name');
  const labels=item.section_labels||{};
  const noOpening=$('#templateOpeningOff'),core=item.template_group==='core';
  noOpening.disabled=noOpening.hidden=core&&item.structure?.opening!=='off';
  $('#templateOpeningCaption').textContent=core?'回复语言':'开场';
  $('#templateOpenEn').textContent=core?'英文':'按公开回复生成英文开场';
  $('#templateOpenZh').textContent=core?'中文':'按公开回复生成中文开场';
  $('#templateSourceTitle').textContent=core?'原始示例':'模板原文';
  $('#templateSourceHint').textContent=core?'仅供对照。决议、金额、交易记录和署名由工作台按实际信息填入。':
    '供对照。起草优先采用上面的分段规则。';
  const editable=templateEditing&&!templateSaving;
  for(const [field,id] of Object.entries({name:'Name',kind:'Kind',opening:'Opening',knowledge:'Knowledge',
      ending_language:'Ending',closing:'Closing',decision:'Decision',reasons:'Reasons',next_steps:'NextSteps',format:'Format'})){
    $('#template'+id+'Label').hidden=locked.has(field)||(field==='opening'&&isReport);
    if(['kind','opening','knowledge','ending_language'].includes(field)){
      $('#template'+(field==='ending_language'?'EndingLanguage':id)).disabled=!editable||locked.has(field)||(field==='opening'&&isReport);
    }
  }
  for(const [key,[id,label]] of Object.entries(templateSectionFields)){
    const caption=$('#'+id+'Caption');
    caption.textContent=labels[key]||label;
    if(key!=='closing')$('#'+id+'Hint').hidden=Boolean(labels[key]);
    $('#'+id).readOnly=!editable||locked.has(key);
  }
  $('#templateName').readOnly=!editable||locked.has('name');
  $('#templateDesc').readOnly=!editable||locked.has('desc');
  $('#templateContent').readOnly=!editable||locked.has('source_text');
  $('#templateReplySections').hidden=kind!=='reply';
  $('#templateReplyEnding').hidden=isReport;
  for(const id of Object.values(templateEndingFields))$('#'+id).readOnly=!editable||locked.has('endings');
  $('#templateEndingFields').hidden=locked.has('endings')||$('#templateEndingLanguage').value==='off';
}
function templateMode(editing,creating=false){
  templateEditing=editing;templateCreating=creating;
  const item=state.templates?.[currentTemplate];
  const allowed=state.session?.role!=='viewer';
  const label=templateLabel(currentTemplate,item);
  $('#templatePane').hidden=!item&&!creating;
  $('#templateModeTitle').textContent=creating?'新增模板':editing?'编辑 · '+label:label;
  $('#templateEditor').hidden=!editing;
  $('#templatePreview').hidden=editing;
  $('#templateTools').hidden=editing;
  $('#templateOriginal').hidden=editing?Boolean(item?.locked_fields?.includes('source_text')):!$('#templateContent').value;
  $('#saveTemplate').hidden=!editing;$('#cancelTemplate').hidden=!editing;
  $('#saveTemplate').disabled=templateSaving;$('#cancelTemplate').disabled=templateSaving;
  $('#editTemplate').hidden=editing||!item||!allowed||item.can_edit===false||templateGroup==='archive';
  $('#draftFromTemplate').hidden=editing||templateGroup==='archive'||!templateSelectable(item);
  $('#taskFromTemplate').hidden=!allowed||templateGroup==='archive';
  $('#templateJumpCore').hidden=templateGroup!=='archive'||!state.templates?.[item?.core_key];
  $('#newTemplate').hidden=!allowed;
  $('#newTemplate').disabled=templateSaving||!allowed;
  templateFields();
}
function templatePreview(item){
  const variants=(item.template_group==='core'&&templateScenes[item.core_key])||
    (Array.isArray(item.variants)?item.variants:[]);
  const guide=variants.length?'<div class="template-variants"><strong>关联情景</strong>'+
    variants.map(v=>'<span>'+esc(v)+'</span>').join('')+'</div>':'';
  $('#templateGuide').innerHTML=guide+(item.hints?'<p>'+esc(item.hints)+'</p>':'');
  const structure=item.structure||{},sections=structure.sections||{};
  const description=item.desc&&item.desc!==item.hints&&item.desc!==templateLabel(currentTemplate,item)?
    '<p class="template-desc">'+esc(item.desc)+'</p>':'';
  const blocks=[],fixed=[];
  if(item.preview_text)blocks.push('<section><strong>通过并结项 · 尾款已付示例</strong>'+
    '<div class="template-rule">'+esc(item.preview_text)+'</div></section>');
  for(const [key,[,label]] of Object.entries(templateSectionFields)){
    if(!sections[key])continue;
    const title=item.section_labels?.[key]||label;
    const rule='<div class="template-rule">'+esc(sections[key])+'</div>';
    if(item.locked_fields?.includes(key))fixed.push('<strong>'+esc(title)+'</strong>'+rule);
    else blocks.push(sections[key].length>240?'<details><summary>'+esc(title)+'</summary>'+rule+'</details>':
      '<section><strong>'+esc(title)+'</strong>'+rule+'</section>');
  }
  if(fixed.length)blocks.push('<details><summary>查看固定段落</summary>'+fixed.join('')+'</details>');
  $('#templatePreview').innerHTML=description+blocks.join('');
}
function fillTemplateFields(name,t={}){
  const structure=t.structure||{},sections=structure.sections||{};
  $('#templateName').value=name;$('#templateDesc').value=t.desc||'';
  $('#templateContent').value=t.source_text??t.template??'';
  $('#templateOriginal').open=false;
  const sourcePanel=$('#roleTemplateSources'),sources=t.role_template?.sources||[];
  sourcePanel.hidden=!sources.length;sourcePanel.textContent='';
  if(sources.length){
    const heading=document.createElement('strong');heading.textContent='历史回帖依据';
    const list=document.createElement('ul');
    for(const source of sources){
      const row=document.createElement('li'),link=document.createElement('a');
      link.href='https://talk.nervos.org/t/'+source.topic_id+'/'+source.floor;
      link.target='_blank';link.rel='noopener noreferrer';
      link.textContent=source.label+' · #'+source.floor;
      row.append(link);list.append(row);
    }
    sourcePanel.append(heading,list);
  }
  $('#templateKind').value=structure.kind||'reply';$('#templateOpening').value=structure.opening||'en';
  $('#templateKnowledge').value=structure.knowledge||'auto';
  $('#templateEndingLanguage').value=structure.ending_language||(structure.opening==='zh'?'zh':'en');
  for(const [key,[id]] of Object.entries(templateSectionFields))$('#'+id).value=sections[key]||'';
  for(const [key,id] of Object.entries(templateEndingFields))$('#'+id).value=structure.endings?.[key]||'';
}
function renderTemplates(){
  const signer=state.session?.draft_identity;
  if(!signer&&templateGroup==='personal')templateGroup='core';
  const roleTab=$('#roleTemplateTab');
  roleTab.hidden=!signer;roleTab.textContent=signer?signer.name+' 的模板':'角色模板';
  const core=templateEntries('core');
  if(templateGroup==='core'&&!core.length)templateGroup='other';
  $('#minutesTemplateTab').textContent='核心模板'+(core.length?' · '+core.length:'');
  for(const [group,id] of Object.entries(templateTabs))$('#'+id).setAttribute('aria-pressed',String(group===templateGroup));
  $('#minutesTemplateHint').hidden=templateGroup!=='core';
  $('#archiveTemplateHint').hidden=templateGroup!=='archive';
  const entries=templateGroup==='core'?core:templateEntries(templateGroup);
  if(!templateCreating&&!entries.some(([name])=>name===currentTemplate)){
    currentTemplate=entries[0]?.[0]||'';
    templateEditing=false;
  }
  let category='';
  $('#templateList').innerHTML=entries.map(([name,item])=>{
    let heading='';
    if(templateGroup==='core'&&item.category&&item.category!==category){
      category=item.category;
      heading='<h3>'+esc(category)+'</h3>';
    }
    const active=name===currentTemplate&&!templateCreating;
    return heading+'<button data-template="'+esc(name)+'" aria-pressed="'+active+'" class="'+(active?'active':'')+'">'+
      esc(templateGroup==='archive'?name:templateLabel(name,item))+'</button>';
  }).join('')||empty(templateGroup==='personal'?'该角色暂无可用的回帖模板':'暂无模板');
  $$('#templateList [data-template]').forEach(x=>x.onclick=()=>{
    if(templateSaving||currentTemplate===x.dataset.template)return;
    if(templateEditing&&!confirm('放弃未保存的模板修改？'))return;
    templateMode(false);currentTemplate=x.dataset.template;renderTemplates();
  });
  const item=state.templates?.[currentTemplate]||{};
  if(!templateEditing)fillTemplateFields(currentTemplate,item);
  templatePreview(item);
  templateMode(templateEditing,templateCreating);
}
for(const [group,id] of Object.entries(templateTabs))$('#'+id).onclick=()=>setTemplateGroup(group);
$('#templateJumpCore').onclick=()=>{
  templateSelections.core=state.templates[currentTemplate]?.core_key||'';
  setTemplateGroup('core');
};
function newTemplate(){
  if(templateSaving)return;
  if(templateEditing&&!confirm('放弃未保存的模板修改？'))return;
  if(!templateCreating)templateSelections[templateGroup]=currentTemplate;
  templateGroup='other';currentTemplate='';fillTemplateFields('');templateMode(true,true);renderTemplates();
  $('#templateName').focus();
}
function cancelTemplate(){
  if(templateCreating)currentTemplate=templateSelections[templateGroup];
  templateMode(false);renderTemplates();
}
function templateStructure(){
  const kind=$('#templateKind').value;
  const keys=kind==='reply'?Object.keys(templateSectionFields):['format'];
  const sections=Object.fromEntries(keys.map(key=>[key,$('#'+templateSectionFields[key][0]).value.trim()])
    .filter(([,value])=>value));
  const endings=Object.fromEntries(Object.entries(templateEndingFields)
    .map(([key,id])=>[key,$('#'+id).value.trim()]).filter(([,value])=>value));
  const result={kind,sections,opening:$('#templateOpening').value,knowledge:$('#templateKnowledge').value,
    ending_language:$('#templateEndingLanguage').value,endings};
  const original=state.templates?.[currentTemplate];
  for(const key of original?.locked_fields||[]){
    if(Object.hasOwn(templateSectionFields,key)){
      if(Object.hasOwn(original.structure?.sections||{},key))result.sections[key]=original.structure.sections[key];
      else delete result.sections[key];
    }else if(Object.hasOwn(result,key)){
      if(Object.hasOwn(original.structure||{},key))result[key]=original.structure[key];
      else delete result[key];
    }
  }
  return result;
}
async function saveTemplate(){
  if(!templateEditing||templateSaving)return;
  const original=templateCreating?'':currentTemplate,item=state.templates?.[original];
  if(state.session?.role==='viewer'||item?.can_edit===false||templateGroup==='archive')return;
  const name=item?.role_template||item?.locked_fields?.includes('name')?original:$('#templateName').value.trim();
  if(!name)return toast('模板名称不能为空',true);
  const content=item?.locked_fields?.includes('source_text')?item.source_text??item.template??'':$('#templateContent').value;
  const structure=templateStructure();
  if(!content.trim()&&!Object.keys(structure.sections).some(key=>key!=='closing'))
    return toast('请填写至少一个正文段落',true);
  templateSaving=true;templateMode(true,templateCreating);
  try{
    const saved=await api('/api/templates/save',{method:'POST',body:JSON.stringify({
      original,name,desc:$('#templateDesc').value,template:content,structure
    })});
    state.templates=saved.templates||(await api('/api/templates')).templates;
    currentTemplate=saved.name;templateEditing=false;templateCreating=false;
    renderTemplates();renderDraftOptions();toast('模板已保存');
  }finally{
    templateSaving=false;templateMode(templateEditing,templateCreating);
  }
}
function copyTemplateText(){
  const {sections}=templateStructure();
  return Object.entries(sections).map(([key,value])=>key==='format'?value:
    '【'+templateSectionFields[key][1]+'】\n'+value).join('\n\n')||$('#templateContent').value;
}


/* ============================== AI 起草 ============================== */
const AI_MODELS={"kimi":["moonshot-v1-8k","moonshot-v1-32k","moonshot-v1-128k","moonshot-v1-auto"],"siliconflow":["deepseek-ai/DeepSeek-V4-Flash","deepseek-ai/DeepSeek-V3","deepseek-ai/DeepSeek-R1","Qwen/Qwen3.6-27B","Qwen/Qwen3-235B-A22B","Qwen/QwQ-32B","Pro/moonshotai/Kimi-K2.6","Pro/Qwen/Qwen3-235B-A22B","zai-org/GLM-5.2","Pro/MiniMaxAI/MiniMax-M2.5"]};
const DRAFT_BUCKET_LABELS={in_progress:'In-Progress',pending:'Pending',submitted:'Submitted',pre_review:'Pre-review'};
// New servers supply a single catalog for settings and drafting. Keep the
// previous two presets only for older workbench responses.
function hasAIProviders(){return Array.isArray(state?.ai_providers)&&state.ai_providers.length>0}
function aiProviders(){
  return hasAIProviders()?state.ai_providers:[
    {id:'siliconflow',label:'Silicon Flow',models:AI_MODELS.siliconflow},
    {id:'kimi',label:'Kimi',models:AI_MODELS.kimi}
  ];
}
function aiProvider(id){return aiProviders().find(item=>item.id===id)}
function effectiveAI(){return state.effective_ai||state.ai||{}}
function aiLabel(ai){
  const scope=ai.scope==='personal'?'个人':'共用';
  const provider=ai.unavailable?'配置不可用':aiProvider(ai.provider)?.label||ai.provider||'未配置';
  return scope+'配置 · '+provider+(ai.base_url?' · '+ai.base_url:'');
}
function aiSummary(ai){
  const key=ai.has_key?'密钥已配置':ai.has_key===false?'尚未配置密钥':'';
  return [aiLabel(ai),ai.model,key].filter(Boolean).join(' · ');
}
function renderDraftModel(){
  const model=$('#draftModel'),ai=effectiveAI();
  const identity=JSON.stringify([state.session?.forum_username,ai.scope,ai.provider,ai.base_url,ai.model]);
  const selected=model.dataset.aiDefault===identity?model.value:ai.model;
  model.dataset.aiDefault=identity;
  $('#draftAIScope').textContent=state.can_manage_personal_ai||hasAIProviders()?' · '+aiLabel(ai):'';
  if(ai.unavailable){
    model.replaceChildren(new Option('请在设置中恢复'+(ai.scope==='personal'?'个人':'共用')+' AI',''));
    return;
  }
  const names=new Set(aiProvider(ai.provider)?.models||[]);
  if(ai.model)names.add(ai.model);
  model.replaceChildren(...[...names].map(name=>new Option(name,name)));
  if(names.has(selected))model.value=selected;
}
function draftProjects(){const c=boardClassified(),byId=new Map(),put=(p,bucket)=>{const labels=[DRAFT_BUCKET_LABELS[bucket],...(p.tags||[])].filter((x,i,a)=>x&&a.indexOf(x)===i);byId.set(String(p.id),{id:p.id,title:replyDisplayTitle(p.title),url:p.url,labels})};for(const bucket of['in_progress','pending','submitted'])for(const p of c[bucket]||[])put(p,bucket);for(const p of preReview())put(p,'pre_review');return [...byId.values()]}
function renderDraftOptions(){
  const type=$("#draftTemplate"),character=$("#draftCharacter"),meeting=$("#draftMeeting");
  const selected={type:type.value,character:character.value,meeting:meeting.value};
  const signer=state.session?.draft_identity;
  const profiles=state.characters||[];
  const ownProfile=profiles.find(profile=>profile.id===signer?.character_id);
  const own=templateEntries('personal');
  type.innerHTML=`<option value="${AUTO_ROLE_TEMPLATE}">自动匹配${own.length?' · '+esc(signer.name):''}</option>`+
    draftTemplateOptions();
  for(const [id,field] of [['draftMatter','matters'],['draftOutcome','outcomes']]){
    const select=$('#'+id),value=select.value;
    select.innerHTML='<option value="">根据已有材料核对</option>'+
      Object.entries(state.draft_situation_options?.[field]||{}).map(([key,label])=>
        `<option value="${esc(key)}">${esc(label)}</option>`).join('');
    if(value&&[...select.options].some(item=>item.value===value))select.value=value;
  }
  const defaultLabel=signer?'默认 · '+(ownProfile?.display_name||signer.name):'默认联络员风格';
  character.innerHTML=`<option value="">${esc(defaultLabel)}</option>`+
    profiles.filter(profile=>profile.enabled).map(profile=>`<option value="${esc(profile.id)}">${esc(profile.display_name||profile.name)}</option>`).join('');
  $('#draftSigner').hidden=!signer;
  $('#draftSigner').textContent=signer?'署名按当前登录身份 · '+signer.name+' (@'+signer.account+')':'';
  meeting.innerHTML='<option value="">不关联</option>'+(state.meetings||[]).filter(item=>!item.automatic||item.resolutions?.length).map(item=>
    `<option value="${esc(item.id)}">${esc(item.date)} · ${esc(item.title)}</option>`).join('');
  renderDraftModel();
  $("#draftProject").innerHTML='<option value="">手动输入 URL</option>'+draftProjects().map(project=>
    `<option value="${esc(project.url)}">${esc(project.labels.map(label=>`[${label}]`).join(' '))} #${esc(String(project.id))} ${esc(project.title)}</option>`).join('');
  syncDraftProjectOption();
  for(const [key,select] of Object.entries({type,character,meeting})){
    if(selected[key]&&[...select.options].some(option=>option.value===selected[key]))select.value=selected[key];
  }
  updateDraftAction();
  loadDraftCompletions();
}

function updateDraftAction(){
  const button=$('#generateDraft'),hint=$('#draftTemplateHint'),value=$('#draftTemplate').value;
  const item=state.templates?.[value];
  hint.textContent=value===AUTO_ROLE_TEMPLATE?
    ($('#draftMeeting').value?'根据项目阶段、本次诉求和已确认的决议匹配模板。':'根据项目阶段和本次诉求匹配模板，可在下方补充起草要求。'):
    value==='打款通知'||value==='首次打款通知'?
      '在补充内容填写本次已打款的期次、金额、币种和交易哈希或 Nervos 交易链接。首款还需比例和项目主网多签地址。可分行填写，简写「首次打款」会提示核对。':
    [item?.category,item?.hints||item?.desc].filter(Boolean).join(' · ');
  hint.hidden=!hint.textContent;
  if(button.dataset.running)return;
  button.textContent='生成单帖草稿';
}
function meetingDraftStatus(row){
  if(row.needs_review&&row.status==='pending')return '待确认';
  return {pending:'待生成',generating:'生成中…',success:'已入待审',
    failed:'生成失败',skipped:'无需回复',blocked:'需人工处理',needs_review:'待确认'}[row.status]||'待生成';
}
let draftOpinionSourceWeek='';
// Completion cards carry their own source. Only the operator selects a meeting.
let completionRequest=0,completionSources=[];
const completionKinds={'结项报告模板':'report','结项 · 确认完成':'short','结项 · 部分验收':'short'};
async function loadDraftCompletions(skip=false){
  const ticket=++completionRequest,panel=$('#draftCompletion'),type=$('#draftTemplate').value;
  if(!panel)return;
  completionSources=[];
  panel.hidden=true;panel.replaceChildren();
  if(skip||!draftTopic||type!==AUTO_ROLE_TEMPLATE&&!completionKinds[type])return;
  let topic;
  try{topic=normalizeManualTopic($('#draftUrl').value).split('/').pop()}catch{return}
  panel.textContent='正在核对结项决议和已有文稿…';panel.hidden=false;
  try{
    const result=await api('/api/ai/drafts/completions',{method:'POST',body:JSON.stringify({topic_id:topic})});
    if(ticket!==completionRequest)return;
    if(result.topic_id&&result.topic_id!==topic)throw new Error('返回的项目与当前主帖不符');
    completionSources=result.sources||[];
    renderDraftCompletions();
  }catch(e){
    if(ticket===completionRequest)panel.textContent='未能核对纪要中的结项文稿。仍可直接生成单帖草稿。'+e.message;
  }
}
function renderDraftCompletions(){
  const panel=$('#draftCompletion'),select=$('#draftMeeting'),template=$('#draftTemplate').value;
  const matching=completionSources.filter(s=>select.value?s.meeting_id===select.value:
    !draftOpinionSourceWeek||s.week===draftOpinionSourceWeek);
  panel.replaceChildren();panel.hidden=!matching.length;
  if(!matching.length)return;
  const help=document.createElement('p');help.className='muted';
  help.textContent='卡片内的操作沿用原结项决议。点击下方「生成单帖草稿」可新建回复，或手选一份已有草稿替换正文。';
  panel.append(help);
  function button(row,text,action,primary=false){
    const b=document.createElement('button');b.type='button';b.textContent=text;b.onclick=action;
    if(primary)b.className='primary';
    row.append(b);
  }
  for(const source of matching){
    if(!source.blocked&&source.meeting_id&&![...select.options].some(option=>option.value===source.meeting_id)){
      select.add(new Option(source.meeting_title||reviewWeekLabel(source.week),source.meeting_id));
    }
    const card=document.createElement('article'),heading=document.createElement('strong'),detail=document.createElement('p');
    heading.textContent=source.decision+' · '+reviewWeekLabel(source.week);
    detail.className='muted';
    detail.textContent=[source.meeting_title,source.round&&'轮次 '+source.round,
      source.budget&&'本次批准 '+source.budget+(/%$/.test(source.budget)?'':' USD'),
      source.payout_ckb&&source.payout_ckb+' CKB'].filter(Boolean).join(' · ');
    card.append(heading,detail);panel.append(card);
    if(source.blocked){
      const notice=document.createElement('p');notice.className='meeting-draft-warning';
      notice.textContent=source.blocked;card.append(notice);
    }
    for(const [kind,label] of Object.entries({short:'结项短回复',report:'正式结项报告'})){
      const existing=source.drafts.filter(d=>d.notice_format===kind);
      const row=document.createElement('div');row.className='actions';
      const canWrite=!source.blocked&&(!completionKinds[template]||kind===completionKinds[template]);
      for(const draft of existing){
        const status={published:'已发布',reviewed:'已审阅',pending:'待审阅'}[draft.status]||'';
        button(row,'查看'+label+' #'+draft.reply_number+' · '+status,()=>openCompletionDraft(draft.id));
        if(canWrite&&draft.status!=='published'&&existing.length===1){
          button(row,'重新生成'+label,()=>generateDraft({source,kind,draft}));
        }
      }
      if(!existing.length&&canWrite)button(row,'新建'+label,()=>generateDraft({source,kind}),true);
      if(row.children.length)card.append(row);
    }
  }
}
async function openCompletionDraft(id){
  if(!mayLeaveReview())return;
  try{
    if(await refreshReviewQueues({opening:true})===false)return;
    const mode=Object.keys(reviewQueues).find(key=>reviewQueues[key].some(item=>item.id===id));
    if(!mode)throw new Error('原稿已移除，请刷新本页');
    reviewQueueMode=mode;reviewWeek=reviewQueues[mode].find(d=>d.id===id).reply_week;
    reviewCategory='';$('#publishedWeek').value='';
    const index=applyReviewWeekFilter().findIndex(d=>d.id===id);
    if(index<0)throw new Error('当前会议筛选未包含此稿，请先取消会议筛选');
    if(switchView('review')){setReviewMode('draft');await selectReviewQueue(mode,index)}
  }catch(e){toast(e.message,true)}
}
function voteLabel(item,empty='留言'){
  const choice=item.decision, vote=item.counted_as||state?.ballot_rules?.counted_as?.[choice];
  if(item.review_scene&&choice)return choice+(item.budget?' · '+(globalThis.PartialSettlement?.label(item)||'建议 '+item.budget):'');
  return choice&&vote&&choice!==vote?choice+'（计入'+vote+'）':choice||empty;
}
function tallyLabel(value){
  return Object.entries(value.votes||{}).map(([vote,n])=>{
    const leaning=value.leaning_votes?.[vote]||0;
    return vote+' '+n+' 票'+(leaning?'（含 '+leaning+' 票倾向）':'');
  }).join(' · ');
}
function describeCommitteeOpinion(item){
  return [item.username+' · '+voteLabel(item,'仅具体意见'),item.note].filter(Boolean).join('\n');
}
function renderMeetingDraftPlan(){
  const panel=$('#meetingDraftPlan');if(!panel)return;
  panel.hidden=!meetingDraftPlan;
  $('#draftMeeting').disabled=meetingDraftBusy;$('#refreshDraftPage').disabled=meetingDraftBusy;
  $('#draftCharacter').disabled=meetingDraftBusy;$('#draftModel').disabled=meetingDraftBusy;
  $('#opinionDraftWeek').disabled=meetingDraftBusy;$('#loadOpinionDraftPlan').disabled=meetingDraftBusy;
  if(!meetingDraftPlan){$('#generateDraft').disabled=meetingDraftBusy||Boolean($('#generateDraft').dataset.running);$('#loadResolution').disabled=meetingDraftBusy;return}
  const fromOpinions=meetingDraftPlan.kind==='committee_opinions';
  $('#meetingDraftPlanTitle').textContent=fromOpinions?'会前意见批量起草 · '+reviewWeekLabel(meetingDraftPlan.week):'会议批量起草清单';
  $('#meetingDraftPlanHint').textContent=fromOpinions?'核对各委员的会前表态与具体意见。选中的草稿将进入待审队列。':'请核对各项目的单项决议。成功起草后，草稿会进入待审队列。';
  $('#meetingDraftOutcomeHead').textContent=fromOpinions?'会前表态':'目标决议';
  $('#meetingDraftNoteHead').textContent=fromOpinions?'委员意见':'会议备注与委员意见';
  const rows=meetingDraftPlan.items||[];
  $('#meetingDraftSummary').textContent=`共 ${meetingDraftPlan.total||0} 项 · 可生成 ${meetingDraftPlan.ready||0} · 无需回复 ${meetingDraftPlan.skipped||0} · 需处理 ${meetingDraftPlan.blocked||0}`;
  $('#meetingDraftRows').innerHTML=rows.map((row,index)=>{
    const locked=meetingDraftBusy||row.action!=='generate'||row.status==='success';
    const notes=[...(row.warnings||[]),...(row.error?[row.error]:[])];
    for(const match of row.match_evidence?.slice(0,3)||[])notes.push(match.source+'：'+match.text);
    const situation=row.draft_situation;
    const stages=situation?[situation.project_stage,situation.request,situation.conclusion].map(item=>item.label):[];
    const opinions=row.committee_opinions?.items||[];
    const details=opinions.length?'<details><summary>'+opinions.length+' 条委员意见</summary>'+
      opinions.map(item=>'<p class="pre-wrap">'+esc(describeCommitteeOpinion(item))+'</p>').join('')+'</details>':'';
    const history=row.reply_history;
    if(history)notes.push(history.history_complete?'委员会公开回复 '+history.committee_replies+' 条':'论坛回复记录可能不完整');
    const project=replyDisplayTitle(row.title||row.project)||'(未命名项目)';
    const alias=replyDisplayTitle(row.project);
    const topic=row.main_post_url?`<a href="${esc(row.main_post_url)}" target="_blank" rel="noreferrer">${esc(project)}</a>`:esc(project);
    return `<tr class="meeting-draft-row status-${esc(row.status||'pending')}" data-index="${index}"><td><input type="checkbox" class="check meeting-draft-check" data-index="${index}" ${row.selected?'checked':''} ${locked?'disabled':''} aria-label="选择 ${esc(project)}"></td><td>${topic}<br><small>${esc(alias===project?'':alias||'')}${row.topic_id&&row.project!=='#'+row.topic_id?` · #${esc(row.topic_id)}`:''}</small></td><td>${esc(row.decision||'—')}${stages.length?`<br><small>${esc(stages.join(' · '))}</small>`:''}</td><td class="meeting-draft-note">${esc(row.note||'')}${details||(!row.note?'—':'')}</td><td>${esc(row.round||'—')}<br><small>${esc(row.budget||'—')}</small></td><td>${row.current_tags?.length?row.current_tags.map(tag).join(' '):'<span class="muted">无标签</span>'}</td><td><select class="meeting-draft-template" data-index="${index}" ${locked?'disabled':''}>${draftTemplateOptions({row,opinions:fromOpinions})}</select></td><td><small>${esc(row.match_reason||'')}${notes.length?`<br><span class="meeting-draft-warning">${esc(notes.join('；'))}</span>`:''}</small></td><td><span class="meeting-draft-status">${esc(meetingDraftStatus(row))}</span>${row.draft_id?`<br><small>草稿 #${esc(row.draft_id)}</small>`:''}</td></tr>`
  }).join('')||`<tr><td colspan="9">${fromOpinions?'该周暂无已保存的委员意见':'此会议没有决议'}</td></tr>`;
  $$('.meeting-draft-check').forEach(input=>input.onchange=()=>{
    const row=rows[Number(input.dataset.index)];if(!row)return;
    row.selected=input.checked;renderMeetingDraftPlan();
  });
  $$('.meeting-draft-template').forEach(select=>select.onchange=()=>{
    const row=rows[Number(select.dataset.index)];if(!row||row.template===select.value)return;
    changeMeetingDraftTemplate(row,select.value);
  });
  const selected=rows.some(row=>row.selected&&row.action==='generate'&&row.status!=='success');
  $('#generateMeetingDrafts').disabled=meetingDraftBusy||!selected;
  $('#generateMeetingDrafts').textContent=meetingDraftBusy?'正在逐项生成…':rows.some(row=>row.status==='failed')?'重试失败及选中项':'一键生成选中草稿';
  $('#openMeetingReview').hidden=!rows.some(row=>row.status==='success');
  $('#meetingDraftProgress').textContent=meetingDraftProgressText;
  $('#generateDraft').disabled=meetingDraftBusy||Boolean($('#generateDraft').dataset.running);$('#loadResolution').disabled=meetingDraftBusy;
}
async function changeMeetingDraftTemplate(row,template){
  if(meetingDraftBusy)return;
  meetingDraftBusy=true;renderMeetingDraftPlan();
  try{
    const original=row.originalTemplate||{template:row.template,reason:row.match_reason};
    const reason=template===original.template?original.reason:'采用本项目手选模板';
    const body=JSON.stringify(meetingDraftPayload({...row,template,match_reason:reason},{}));
    const guard=await api('/api/ai/drafts/template-guard',{method:'POST',body});
    row.originalTemplate=original;
    row.template=template;
    row.selected=row.selected&&guard.selected;
    row.match_reason=reason;
    row.warnings=[...(guard.warnings||[])];
    if(row.committee_opinions?.conflict)row.warnings.push('委员表态有分歧，请核对措辞');
  }catch(error){toast(error.message,true)}
  finally{meetingDraftBusy=false;renderMeetingDraftPlan()}
}
async function loadOpinionDraftWeeks(){
  const select=$('#opinionDraftWeek'),fallback=reviewWeekKey(new Date().toISOString());
  if(!select.options.length)select.add(new Option(reviewWeekLabel(fallback)+'（本周）',fallback));
  const value=await api('/api/ai/opinion-drafts/weeks');
  const previous=select.value,current=value.current_week;
  const weeks=[...new Set([current,...value.weeks])].sort().reverse();
  const preferred=value.weeks.includes(current)?current:value.weeks[0]||current;
  select.replaceChildren(...weeks.map(week=>new Option(reviewWeekLabel(week)+(week===current?'（本周）':''),week)));
  select.value=select.dataset.loaded&&weeks.includes(previous)?previous:preferred;
  select.dataset.loaded='true';
}
async function loadOpinionDraftPlan(){
  if(meetingDraftBusy||$('#generateDraft').dataset.running)return;
  const button=$('#loadOpinionDraftPlan');
  meetingDraftBusy=true;button.textContent='正在读取会前意见…';renderMeetingDraftPlan();
  try{
    await loadOpinionDraftWeeks();
    const week=$('#opinionDraftWeek').value;
    meetingDraftPlan=await api('/api/ai/opinion-drafts/plan',{method:'POST',body:JSON.stringify({week})});
    meetingDraftProgressText='';$('#resolutionPreview').textContent='';
  }catch(e){meetingDraftPlan=null;toast(e.message,true)}
  finally{
    meetingDraftBusy=false;button.textContent='读取会前意见并批量起草';renderMeetingDraftPlan();
    if(meetingDraftPlan)$('#meetingDraftPlan').scrollIntoView({block:'nearest'});
  }
}
async function loadMeetingDraftPlan(){
  if(meetingDraftBusy||$('#generateDraft').dataset.running)return;
  const meeting_id=$('#draftMeeting').value;
  const selected=$('#draftTemplate').value;
  if(selected!==AUTO_ROLE_TEMPLATE&&!templateSelectable(state.templates?.[selected],true)){
    return toast('此模板仅适用于单帖起草。批量起草请改用自动匹配或其他模板。',true);
  }
  if(!meeting_id){$('#resolutionPreview').textContent='';return toast('批量匹配需要选择会议。单帖请直接点击「生成单帖草稿」。',true)}
  const button=$('#loadResolution');meetingDraftBusy=true;button.textContent='正在读取并匹配…';renderMeetingDraftPlan();$('#resolutionPreview').textContent='正在读取主帖与当前标签…';
  try{
    const result=await api('/api/ai/meeting-drafts/plan',{method:'POST',body:JSON.stringify({meeting_id,template:$('#draftTemplate').value})});
    meetingDraftPlan=result;meetingDraftProgressText='匹配完成，请核对后勾选';$('#resolutionPreview').textContent=`已匹配 ${result.total||0} 项`;renderMeetingDraftPlan();
  }catch(e){meetingDraftPlan=null;renderMeetingDraftPlan();$('#resolutionPreview').textContent='匹配失败';toast(e.message,true)}
  finally{meetingDraftBusy=false;button.textContent='📋 读取会议纪要并匹配';renderMeetingDraftPlan()}
}
$('#openAgenda').onclick=()=>switchView('meeting-items');
function draftGenerationOptions(){
  // A partial or older workbench snapshot may not include AI metadata. Let
  // the server resolve the saved route instead of guessing a provider.
  const provider=effectiveAI().provider;
  return {character:$('#draftCharacter').value,knowledge_mode:$('#draftKnowledge').value,
    ...(provider?{provider,model:$('#draftModel').value}:{}),use_weekly_report:$('#draftUseWeekly').checked};
}
function meetingDraftPayload(row,options=draftGenerationOptions(),plan=meetingDraftPlan){
  const common={...options,template:row.template,topic_url:row.main_post_url};
  const snapshot=row.committee_opinions;
  const evidence=snapshot?{opinion_week:snapshot.week,opinion_fingerprint:snapshot.fingerprint}:{opinion_fingerprint:''};
  if(plan.kind==='committee_opinions')return {...common,...evidence,opinion_batch:true};
  return {...common,...evidence,meeting_id:plan.meeting_id,resolution_index:row.resolution_index,
    resolution_fingerprint:row.resolution_fingerprint,match_reason:row.match_reason};
}
function rewriteConfirmation(number,original,character,fallback=''){
  const signer=state.session?.draft_identity;
  const name=signer?.name||'本地模板（未绑定登录身份）';
  const signature=original?.account&&original.account!==signer?.account
    ?'署名将从 '+(original.name||original.account)+' 改为 '+name
    :'本次署名为 '+name;
  const voice=fallback?'原口吻 '+fallback+' 已停用或不可用，将使用默认口吻':'本次口吻为 '+(character||'默认口吻');
  return '重新生成回复 #'+number+' 将替换当前正文，归档本轮批注和审阅记录，开始新一轮审阅。\n'+
    signature+'。'+voice+'。继续吗？';
}
function separateReplyLabel(draft){
  return draft.first_notice?'首款通知':draft.standalone?'独立回复':'';
}
function draftDestinationKind(draft){
  const labels=window.MinutesTable?.completionLabels||{short:'结项短回复',report:'正式结项报告'};
  return separateReplyLabel(draft)||labels[draft.notice_format]||(draft.meeting_id?'决议回复':'回复');
}
function confirmDraftReplacement(target,content){
  return new Promise(resolve=>{
    const box=document.createElement('dialog');
    box.className='comment-dialog';
    box.setAttribute('aria-labelledby','draftReplacementTitle');
    box.innerHTML='<h3 id="draftReplacementTitle">核对要覆盖的草稿</h3><strong></strong><p class="comment-hint"></p>'+
      '<label>新正文预览<textarea readonly rows="12"></textarea></label>'+
      '<p role="status">请核对新正文中的决议、金额和署名。确认后仅替换正文，保留原稿的周次、来源、决议和资金记录。旧正文、批注和审阅记录将归档，需重新审阅，不会自动发帖。</p>'+
      '<div class="actions"><button type="button" data-cancel>仅保留预览</button><button type="button" class="primary">确认覆盖正文</button></div>';
    box.querySelector('strong').textContent=reviewWeekLabel(target.week)+' · '+draftDestinationKind(target)+' #'+target.reply_number;
    box.querySelector('.comment-hint').textContent=[target.decision&&'原决议 · '+target.decision,
      target.template&&'原模板 · '+templateLabel(target.template)].filter(Boolean).join('　');
    box.querySelector('textarea').value=content;
    function finish(accepted){box.close();box.remove();resolve(accepted)}
    box.querySelector('.primary').onclick=()=>finish(true);
    box.querySelector('[data-cancel]').onclick=()=>finish(false);
    box.oncancel=event=>{event.preventDefault();finish(false)};
    document.body.append(box);box.showModal();
    box.querySelector('[data-cancel]').focus();
  });
}
async function saveDraftReplacement(result,choice,isCurrent){
  const {replacement:target,content,topic_id}=result;
  if(!target||target.id!==choice.target_id||target.revision!==choice.target_revision||
      !target.round_token||target.round_token!==choice.target_round_token||
      !content?.trim()||String(topic_id)!==normalizeManualTopic($('#draftUrl').value).split('/').pop()){
    throw new Error('无法核对目标稿件，请重新选择。');
  }
  const checkPreview=()=>{
    if(!isCurrent()||$('#draftOutput').value!==content.replace(/\r\n?/g,'\n'))throw new Error('预览内容已变化，请重新核对。');
  };
  $('#draftStatus').textContent='已生成预览，请核对后确认覆盖。';
  if(!await confirmDraftReplacement(target,content))return false;
  checkPreview();
  const {id,revision,round_token,decision_stamp}=target;
  const edit={id,revision,round_token,decision_stamp,topic_id,content,replace_body_only:true};
  const save=body=>api('/api/drafts/edit',{method:'POST',body:JSON.stringify(body)});
  let updated;
  try{
    updated=await save(edit);
  }catch(error){
    if(!error.manualSave||error.status!==400)throw error;
    checkPreview();
    if(!confirm('按人工全文保存？\n\n'+error.manualSave+'\n\n确认后将原样保存预览中的全文。'))return false;
    updated=await save({...edit,manual_full_text:true});
  }
  if(updated?.id!==id)throw new Error('未收到目标草稿的保存结果，请到审阅队列核对。');
  return true;
}
async function chooseDraftGeneration(payload, title='',isCurrent=()=>true){
  const result=await api('/api/ai/drafts/choices',{method:'POST',body:JSON.stringify(payload)});
  if(!isCurrent())return null;
  if(!result.drafts.length)return {};
  return new Promise(resolve=>{
    const box=document.createElement('dialog');
    box.innerHTML='<h2>选择起草操作</h2><p></p><form><label>已有草稿 <select required></select></label><div class="actions"><button type="button" data-new>新建一份回复</button><button type="submit" class="primary">重新生成所选草稿</button><button type="button" data-cancel>取消</button></div></form>';
    box.querySelector('p').textContent=(title?title+' · ':'')+reviewWeekLabel(result.week);
    const select=box.querySelector('select');
    const manual=payload.manual_destination===true;
    const mayReplace=['operator','administrator','approver'].includes(state?.session?.role);
    const labels=window.MinutesTable?.completionLabels||{};
    const requested=payload.notice_format||completionKinds[payload.template];
    const paymentTemplate=['打款通知','首次打款通知'].includes(payload.template);
    const canReplace=draft=>{
      if(manual)return mayReplace&&draft.status!=='published'&&!draft.floor&&!draft.published_post_id;
      if(draft.standalone)return false;
      if(draft.first_notice)return paymentTemplate&&!payload.meeting_id;
      if(!draft.notice_format)return !requested;
      if(!requested&&payload.template!==AUTO_ROLE_TEMPLATE||requested&&draft.notice_format!==requested)return false;
      return !draft.meeting_id||draft.meeting_id===payload.meeting_id&&
        (!payload.resolution_fingerprint||draft.resolution_fingerprint===payload.resolution_fingerprint);
    };
    select.add(new Option(manual?'请选择要覆盖的草稿':'请选择要重新生成的草稿',''));
    for(const draft of result.drafts){
      const label=draft.status==='reviewed'?'已审阅':'待审阅';
      const kind=draftDestinationKind(draft);
      const signed=draft.signer?' · 署名 '+(draft.signer.name||draft.signer.account):'';
      const week=manual?(draft.week||result.week)+' 起 · ':'';
      const created=draft.created_at?' · '+fmtDate(draft.created_at):'';
      const option=new Option(`${week}${kind} #${draft.reply_number}${signed} · ${label}${created}`,String(draft.id));
      option.disabled=!canReplace(draft);
      select.add(option);
    }
    const submit=box.querySelector('[type=submit]');
    if(manual){
      box.className='comment-dialog';
      box.querySelector('p').textContent='新建回复归入 '+reviewWeekLabel(result.week)+'。也可手选同帖任一周的未发布草稿，先预览新正文，确认后再覆盖。';
      submit.textContent='生成覆盖预览';
      select.onchange=()=>{
        submit.disabled=!select.value;
        submit.classList.toggle('primary',!!select.value);
        box.querySelector('[data-new]').classList.toggle('primary',!select.value);
      };
      select.onchange();
    }else if(labels[requested]&&result.drafts.some(d=>d.notice_format)){
      box.querySelector('[data-new]').textContent='新建'+labels[requested];
    }
    if(!result.drafts.some(canReplace)){
      select.options[0].textContent=manual?'没有可覆盖的草稿，可新建回复':'已有其他类型的草稿，将保留原稿';
      submit.disabled=true;
    }
    if(!manual&&result.drafts.length===1&&!result.drafts[0].first_notice&&canReplace(result.drafts[0]))select.value=String(result.drafts[0].id);
    function finish(value){box.close();box.remove();resolve(value)}
    box.querySelector('form').onsubmit=event=>{
      event.preventDefault();
      const draft=result.drafts.find(row=>String(row.id)===select.value);
      if(!draft||!canReplace(draft))return;
      if(!manual&&(draft.round_token||draft.signer?.account&&draft.signer.account!==state.session?.draft_identity?.account)&&
          !confirm(rewriteConfirmation(draft.reply_number,draft.signer,payload.character)))return;
      finish({target_id:draft.id,target_revision:draft.revision,
        ...(manual?{replace_body_only:true}:{}),
        ...(draft.round_token?{target_round_token:draft.round_token}:{})});
    };
    box.querySelector('[data-new]').onclick=()=>finish({});
    box.querySelector('[data-cancel]').onclick=()=>finish(null);
    box.oncancel=event=>{event.preventDefault();finish(null)};
    document.body.append(box);box.showModal();
  });
}
// Whole CKB, half up. Use the same integer math as the server, never a float or reciprocal.
function grantPreviewTotal(usd,price){
  if(!/^\d{1,9}(?:\.\d{1,2})?$/.test(usd)||!/^\d{1,9}(?:\.\d{1,12})?$/.test(price))return null;
  const units=value=>{const [part,fraction='']=value.split('.');return BigInt(part+fraction.padEnd(12,'0'))};
  const n=units(usd),d=units(price);
  return n&&d?(n*2n+d)/(d*2n):null;
}
function confirmApprovalTerms(data){
  return new Promise(resolve=>{
    const box=$('#approvalDialog'),form=$('#approvalForm'),error=$('#approvalError');
    const decision=$('#approvalDecision'),amount=$('#approvalAmount'),scope=$('#approvalScope');
    const budgetOnly=$('#approvalBudgetOnly'),scheduleOnly=$('#approvalScheduleOnly'),reviewNotes=$('#approvalReviewNotes');
    const schedule=$('#approvalSchedule'),rate=$('#approvalRate');
    const first=$('#approvalFirstPercent'),remaining=$('#approvalRemainingPercent');
    const wallet=$('#approvalWallet'),time=$('#approvalTime');
    if(box.open)throw new Error('请先完成当前立项通知的核对。');
    form.reset();
    $('#approvalProject').textContent=replyDisplayTitle(data.title)||data.project||'';
    const warnings=$('#approvalWarnings'),evidence=$('#approvalEvidence');
    warnings.textContent=(data.warnings||[]).join('\n');warnings.hidden=!warnings.textContent;
    $('#approvalNotes').textContent=(data.notes||[]).join('\n\n');
    evidence.hidden=!data.notes?.length;evidence.open=false;
    reviewNotes.textContent=(data.review_notes||[]).join('\n\n');
    $('#approvalReview').hidden=!reviewNotes.textContent;
    reviewNotes.scrollTop=0;
    decision.value=data.conditional?'conditional':'approved';
    decision.disabled=!!data.conditional_locked;
    budgetOnly.checked=!!(data.conditional&&data.budget_only);
    scheduleOnly.checked=!!(data.conditional&&data.schedule_only&&!budgetOnly.checked);
    amount.value=data.amount||'';amount.readOnly=!!data.amount_locked;
    $('#approvalLocked').hidden=!amount.readOnly;
    const total=$('#approvalTotal'),source=$('#approvalQuoteSource'),refresh=$('#approvalRefresh');
    const submit=form.querySelector('button[type="submit"]');
    const previous=String(data.previous_rate||''),usePrevious=$('#approvalUsePrevious');
    const oldTotal=/^\d+$/.test(data.previous_total)?BigInt(data.previous_total).toLocaleString('en-US'):'';
    $('#approvalPrevious').hidden=!previous;
    $('#approvalPreviousSummary').textContent=previous?'原起草价 '+previous+' USD/CKB'+(oldTotal?' · 原折算 '+oldTotal+' CKB':''):'';
    let quote=data.quote,closed=false,reused=false;
    const auto=()=>!reused&&quote&&rate.value.trim()===quote.rate;
    const expired=()=>auto()&&Date.now()>=quote.expires_at*1000;
    function updateTotal(){
      const usd=amount.value.trim(),price=rate.value.trim(),ckb=grantPreviewTotal(usd,price);
      $('#approvalConversion').textContent=ckb?'批准 '+usd+' USD · 参考价 '+price+' USD/CKB':'';
      total.textContent=ckb?'折算总额 · '+ckb.toLocaleString('en-US')+' CKB':'请核对美元金额和 CKB 单价';
      source.textContent=auto()?quote.source+' · '+fmtDate(quote.as_of*1000)+(expired()?' · 报价已过期，请刷新':' · 四舍五入到整枚'):
        price?(reused?'沿用原起草价 · ':'')+'手动核对 · 四舍五入到整枚':'未取得当前报价，请刷新或手动输入单价';
    }
    function busy(flag){refresh.disabled=rate.disabled=submit.disabled=usePrevious.disabled=flag;refresh.textContent=flag?'获取中…':'刷新报价'}
    busy(false);
    rate.value=data.rate||'';
    amount.oninput=()=>{error.hidden=true;updateTotal()};
    rate.oninput=()=>{reused=false;error.hidden=true;updateTotal()};
    usePrevious.onclick=()=>{
      if(!previous||closed)return;
      reused=true;rate.value=previous;error.hidden=true;updateTotal();
    };
    updateTotal();
    const timer=setInterval(()=>{if(expired())updateTotal()},10000);
    refresh.onclick=async()=>{
      busy(true);error.hidden=true;
      try{
        const result=await api('/api/ai/approval-quote',{method:'POST',body:'{}'});
        if(closed||!box.open)return;
        if(!result.quote)throw new Error('未取得有效的 CKB 单价，请稍后重试或手动输入。');
        quote=result.quote;rate.value=quote.rate;reused=false;
      }catch(err){
        if(!closed&&box.open){
          if(auto())rate.value='';
          quote=null;error.textContent=err.message;error.hidden=false;
        }
      }finally{if(!closed&&box.open){busy(false);updateTotal()}}
    };
    scope.value=data.scope||'';
    schedule.value=['standard','milestone','unspecified'].includes(data.schedule)?data.schedule:'milestone';
    first.value=data.first_percent??20;
    const hasSplit=()=>schedule.value==='milestone'||schedule.value==='standard';
    const firstPercent=()=>/^[1-9]\d?$/.test(first.value)?Number(first.value):null;
    first.oninput=()=>{
      $('#approvalSplit').hidden=first.disabled=!hasSplit();
      first.required=hasSplit();
      const percent=firstPercent();
      first.setAttribute('aria-invalid',String(hasSplit()&&percent===null));
      remaining.textContent=!hasSplit()?'':percent===null?'余款 —':'余款 '+(100-percent)+'%';
      error.hidden=true;
    };
    first.oninput();
    wallet.checked=!!data.wallet_needed;time.checked=!!data.time_known;
    error.hidden=true;
    function updateConditions(){
      const conditional=decision.value==='conditional';
      $('#approvalBudgetOnlyField').hidden=budgetOnly.disabled=!conditional;
      if(!conditional)budgetOnly.checked=false;
      scheduleOnly.disabled=!conditional||!hasSplit();
      if(scheduleOnly.disabled)scheduleOnly.checked=false;
      $('#approvalScopeField').hidden=scope.disabled=budgetOnly.checked||scheduleOnly.checked;
      scope.required=conditional&&!scope.disabled;
      $('#approvalScopeLabel').textContent=scope.required?'已确认的范围与条件（必填）':'本次范围（可选）';
      error.hidden=true;
    }
    decision.onchange=updateConditions;
    schedule.onchange=()=>{first.oninput();updateConditions()};
    budgetOnly.onchange=()=>{if(budgetOnly.checked)scheduleOnly.checked=false;updateConditions()};
    scheduleOnly.onchange=()=>{if(scheduleOnly.checked)budgetOnly.checked=false;updateConditions()};
    decision.onchange();
    let terms=null;
    const invalid=(field,message)=>{error.textContent=message;error.hidden=false;field.focus()};
    form.onsubmit=event=>{
      event.preventDefault();
      const usd=amount.value.trim(),price=rate.value.trim(),conditional=decision.value==='conditional';
      const budget_only=conditional&&budgetOnly.checked,text=scope.disabled?'':scope.value.trim();
      if(!/^\d{1,9}(?:\.\d{1,2})?$/.test(usd)||!/[1-9]/.test(usd))
        return invalid(amount,'请填写大于零的批准金额，最多两位小数，不带币种或千分位。');
      if((scope.required&&!/\p{L}/u.test(text))||text.length>1000)
        return invalid(scope,'请用 1000 字以内的中英文说明本次范围和条件。');
      if(hasSplit()&&firstPercent()===null)return invalid(first,'首款比例请填写 1 到 99 的整数。');
      if(!/^\d{1,9}(?:\.\d{1,12})?$/.test(price)||!/[1-9]/.test(price))
        return invalid(rate,'请获取或填写当前 CKB 单价，须大于零且最多十二位小数。');
      if(submit.disabled)return;
      if(expired())return invalid(rate,'报价已过期，请刷新报价再确认。');
      if(!grantPreviewTotal(usd,price))return invalid(rate,'折算结果不足 1 CKB，请核对金额与单价。');
      terms={fingerprint:data.fingerprint,conditional,budget_only,amount:usd,
        scope:text,rate:price,...(auto()?{quote}:{}),schedule:schedule.value,wallet_needed:wallet.checked,time_known:time.checked};
      if(hasSplit())terms.first_percent=firstPercent();
      if(scheduleOnly.checked)terms.schedule_only=true;
      box.close();
    };
    $('#approvalCancel').onclick=()=>box.close();
    box.onclose=()=>{
      closed=true;clearInterval(timer);refresh.onclick=usePrevious.onclick=amount.oninput=rate.oninput=null;
      decision.onchange=budgetOnly.onchange=scheduleOnly.onchange=schedule.onchange=first.oninput=null;
      box.onclose=null;form.onsubmit=null;form.reset();
      $('#approvalNotes').textContent=reviewNotes.textContent=warnings.textContent='';
      resolve(terms);
    };
    box.showModal();
    $('.approval-body').scrollTop=0;
    if(!amount.value)amount.focus();
    else if(scope.required&&!scope.value)scope.focus();
  });
}
function confirmFirstPayment(data){
  return new Promise(resolve=>{
    const box=document.createElement('dialog');
    box.id='firstPaymentDialog';
    box.className='comment-dialog';
    box.setAttribute('aria-labelledby','firstPaymentTitle');
    box.innerHTML=`<form>
      <h3 id="firstPaymentTitle">核对首次打款</h3>
      <strong></strong>
      <p class="comment-hint">交易哈希 · <a target="_blank" rel="noopener noreferrer"></a></p>
      <label>项目主网多签地址<textarea name="wallet" required spellcheck="false" placeholder="粘贴已核对的 ckb1… 多签地址"></textarea></label>
      <p class="comment-hint">请先核对链上交易、金额和多签地址。确认后仅生成待审草稿，不会转账或发帖。</p>
      <p role="alert"></p>
      <div class="actions"><button type="button">取消</button>
        <button type="submit" class="primary">确认已打款并起草</button></div>
    </form>`;
    box.querySelector('strong').textContent=`项目 #${data.topic_id} · 首款 ${data.percent}% · ${data.amount} CKB`;
    const link=box.querySelector('a'),wallet=box.querySelector('textarea');
    link.href='https://explorer.nervos.org/en/transaction/'+data.tx_hash;
    link.textContent=data.tx_hash;
    wallet.value=data.wallet||'';
    wallet.readOnly=!!data.wallet;
    function finish(value){box.close();box.remove();resolve(value)}
    const cancel=box.querySelector('[type=button]');
    cancel.dataset.discardEdit='';
    cancel.onclick=()=>finish(null);
    box.oncancel=event=>{event.preventDefault();finish(null)};
    box.querySelector('form').onsubmit=event=>{
      event.preventDefault();
      const address=wallet.value.trim();
      if(!/^ckb1[a-z0-9]{20,}$/.test(address)){
        box.querySelector('[role=alert]').textContent='请填写完整的 CKB 主网多签地址。';
        wallet.focus();return;
      }
      finish({...data,wallet:address,confirmed:true});
    };
    document.body.append(box);box.showModal();
    (data.wallet?cancel:wallet).focus();
  });
}
async function requestReplyDraft(payload,isCurrent=()=>true){
  const send=async terms=>await api('/api/ai/draft',{method:'POST',body:JSON.stringify({
    ...payload,approval_preview:true,...(terms?{approval_terms:terms}:{})
  })},false);
  try{return await send()}
  catch(error){
    if(!isCurrent()||error.status!==409||!error.approvalConfirmation)throw error;
    const terms=await confirmApprovalTerms(error.approvalConfirmation);
    if(!terms||!isCurrent())return null;
    try{return await send(terms)}
    catch(changed){
      if(changed.status===409)throw new Error(changed.message+'。请刷新本轮材料并重新核对后再起草。');
      throw changed;
    }
  }
}
async function generateSelectedMeetingDrafts(){
  if(meetingDraftBusy||!meetingDraftPlan)return;
  const rows=meetingDraftPlan.items.filter(row=>row.selected&&row.action==='generate'&&row.status!=='success');
  if(!rows.length)return toast('请先勾选需要生成的项目',true);
  const options=draftGenerationOptions();
  meetingDraftBusy=true;let succeeded=0,failed=0,cancelled=0;
  try{
    for(let i=0;i<rows.length;i++){
      const row=rows[i];row.status='generating';row.error='';meetingDraftProgressText=`正在生成第 ${i+1}/${rows.length} 项：${replyDisplayTitle(row.project)}`;renderMeetingDraftPlan();
      try{
        const payload=meetingDraftPayload(row,options);
        const choice=await chooseDraftGeneration(payload,replyDisplayTitle(row.title||row.project));
        const result=choice?await requestReplyDraft({...payload,...choice}):null;
        if(!result){row.status='pending';row.error='本次已取消';cancelled++;continue}
        if(!result.content||!result.draft_id)throw new Error('未生成可入队草稿');
        row.draft_id=result.draft_id;
        row.status='success';row.selected=false;succeeded++;
      }catch(error){row.status='failed';row.error=error.message;row.selected=true;failed++}
      meetingDraftProgressText=`已完成第 ${i+1}/${rows.length} 项`;renderMeetingDraftPlan();
    }
    const blocked=(meetingDraftPlan.items||[]).filter(row=>row.action!=='generate').length;
    meetingDraftProgressText=`本次成功 ${succeeded} 项，失败 ${failed} 项，取消 ${cancelled} 项，另有 ${blocked} 项未纳入`;
    if(succeeded)await loadReviewBadge();
  }finally{meetingDraftBusy=false;renderMeetingDraftPlan()}
}
function draftSituationLines(situation){
  if(!situation)return [];
  return [['项目阶段','project_stage'],['本次诉求','request'],['本次结论','conclusion']].map(([label,key],index)=>{
    const basis=situation[key];
    return (index+1)+'. '+label+' · '+basis.label+'（'+basis.source+'）'+(basis.detail?' · '+basis.detail:'');
  });
}
// All routes into the single-post editor share one topic boundary. A different
// slug or floor in the same Talk topic keeps the operator's current material.
let draftTopic='',draftTopicUrl='',draftTopicRevision=0;
function draftTopicKey(url){
  try{return normalizeManualTopic(url)}catch{return url.trim()}
}
function syncDraftProjectOption(){
  const select=$('#draftProject'),key=draftTopicKey($('#draftUrl').value);
  select.value=[...select.options].find(option=>draftTopicKey(option.value)===key)?.value||'';
}
function clearDraftInput(){
  draftTopicRevision++;
  $('#draftSupplement').value='';
  $('#draftOutput').value='';
  $('#draftPrompt').value='';
  $('#draftOpenOriginal').hidden=true;
  $('#draftOpenOriginal').removeAttribute('href');
  showDraftContext(null);
  SparkEdits.sync();
}
$('#discardDraftInput').onclick=()=>{
  if(!confirm('清空本页的补充内容和回复预览？已入队的草稿会保留。'))return;
  clearDraftInput();
  $('#draftStatus').textContent='已清空本页输入。';
};
function setDraftTopic(url,context=null){
  const key=draftTopicKey(url),previous=draftTopic;
  const replace=!!previous&&key!==previous;
  if(replace&&SparkEdits.draft()&&!confirm('当前项目有补充内容或可编辑预览。清空这些内容并继续？')){
    $('#draftUrl').value=draftTopicUrl;
    syncDraftProjectOption();
    return null;
  }
  $('#draftUrl').value=draftTopicUrl=url;
  syncDraftProjectOption();
  if(replace)clearDraftInput();
  if(key===previous){
    if(context){draftOpinionSourceWeek=context.week;loadDraftCompletions(context.preReview)}
    return false;
  }
  draftTopic=key;
  draftTopicRevision++;
  $('#draftMatter').value='';$('#draftOutcome').value='';
  draftOpinionSourceWeek=context?.week||'';
  loadDraftCompletions(context?.preReview);
  if(!previous)return false;
  $('#draftStatus').textContent='已清空上一项目的起草内容，请核对当前项目后填写。';
  return true;
}
function approvalSummary(approval){
  const condition=approval.budget_only?'（仅调整金额）':approval.schedule_only?'（仅调整拨款方式）':'';
  const conclusion=approval.conditional?'有条件通过'+condition:'通过';
  const amount=approval.amount?approval.amount+' USD':'金额待核对';
  const grant=approval.ckb_total?amount+' → '+BigInt(approval.ckb_total).toLocaleString('en-US')+' CKB':amount;
  return [conclusion,grant,approval.confirmed?'已核对':'待核对'].join(' · ');
}
function draftContextLines(context){
  if(!context)return [];
  const history=context.history,lines=draftSituationLines(context.draft_situation);
  if(context.approval)lines.push('立项通知 · '+approvalSummary(context.approval));
  if(context.selected_template)lines.push('采用模板 · '+context.selected_template);
  if(context.opening&&history){
    const count=history.committee_replies;
    lines.push(history.history_complete?'已读取 '+count+' 条委员会公开回复':
      '论坛记录可能不完整，已看到 '+count+' 条委员会公开回复，采用中性开场');
    if(history.applicant_reply)lines.push('申请人最近回复 · #'+history.applicant_reply);
    lines.push(context.opening);
  }
  if(context.signer&&context.materials?.closing)lines.push('署名 · '+context.signer.name);
  if(context.style_character)lines.push('人物风格 · '+context.style_character);
  const sources=context.sources||[];
  const opinions=context.committee_opinions;
  if(opinions)lines.push('会前意见 · '+opinions.count+' 位委员 · '+reviewWeekLabel(opinions.week)+
    (opinions.conflict?' · 表态有分歧':opinions.formal_review?' · 正式立项评审 '+opinions.decision:opinions.decision?' · 拟议'+opinions.decision:''));
  for(const warning of context.writing?.warnings||context.quality_warnings||[])lines.push('⚠ '+warning);
  const weekly=context.materials?.forum_weekly;
  if(weekly)lines.push('巡查周报 · '+(weekly.period||weekly.title)+' · '+weekly.entries.length+' 条');
  if(context.ending)lines.push('收尾 · '+context.ending);
  lines.push(sources.length?'技术知识 · '+sources.map(item=>item.file+' / '+item.heading).join('、'):
    '本次未引用 CKB 技术知识条目');
  return lines;
}
function showDraftContext(context){
  $('#draftContext').hidden=!context;
  $('#draftContextContent').textContent=draftContextLines(context).join('\n');
  appendLiaisonStyle($('#draftContextContent'),context?.liaison_style);
  appendReplyBrief($('#draftContextContent'),context?.reply_brief);
  globalThis.WritingReview?.evidence($('#draftContextContent'),context?.evidence_review);
  if(context?.evidence_review?.needs_review)$('#draftContext').open=true;
}
function appendReplyBrief(container,brief){
  if(!brief)return;
  const labels={minute:'本轮原文',observation:'观察或核验',requirement:'已确认的请求',suggestion:'可选建议',assistance:'可提供的协助',
    arrangement:'委员会安排',reason:'评审理由',unclear:'性质待核对'};
  const panel=document.createElement('details'),summary=document.createElement('summary');
  panel.className='liaison-style reply-brief';
  summary.textContent='对外沟通提纲 · 对照本轮依据';
  panel.append(summary);
  const add=(title,body)=>{
    const line=document.createElement('p'),heading=document.createElement('strong');
    heading.textContent=title+'　';line.append(heading,document.createTextNode(body));panel.append(line);
  };
  for(const item of brief.items||[]){
    const kind=item.condition?'明确条件':labels[item.kind]||'待核对';
    add(item.source+' · '+kind,item.text);
  }
  for(const item of brief.thread||[]){
    add('同帖 #'+item.floor+' · '+(item.role==='liaison'?'联络员':'申请人'),(item.signals||[]).join('、')+'（仅供语气参考）');
  }
  for(const warning of brief.warnings||[])add('需核对',warning);
  if(panel.childElementCount>1)container.append(panel);
}
function appendLiaisonStyle(container,style){
  if(!style)return;
  const panel=document.createElement('details'),summary=document.createElement('summary');
  panel.className='liaison-style';
  summary.textContent=style.match==='style_only'?'未匹配同场景回帖 · 仅使用通用指引':'xingtian 已发布回复 · 仅供措辞参考';
  panel.append(summary);
  if(style.guide){
    const guide=document.createElement('p');guide.textContent=style.guide;panel.append(guide);
  }
  const seen=new Set();
  for(const source of style.sources||[]){
    const topic=String(source?.topic_id),floor=String(source?.floor);
    if(!/^[1-9]\d*$/.test(topic)||!/^[1-9]\d*$/.test(floor))continue;
    const url='https://talk.nervos.org/t/'+topic+'/'+floor;
    if(seen.has(url))continue;
    const link=document.createElement('a');
    link.href=url;link.target='_blank';link.rel='noopener noreferrer';
    link.textContent='#'+topic+' · 第 '+floor+' 楼 ↗';
    panel.append(link);seen.add(url);
    if(seen.size===3)break;
  }
  if(style.guide||seen.size)container.append(panel);
}
function confirmCommitteeReview(confirmation){
  return new Promise(resolve=>{
    const box=document.createElement('dialog');
    box.innerHTML='<h2>确认本轮立项评审结论</h2><p></p><label>起草结论 <select><option value="">请选择</option><option value="approved">通过</option><option value="deferred">待定</option><option value="rejected">拒绝</option></select></label><form class="actions"><button type="submit" class="primary" disabled>按此结论起草</button><button type="button">取消</button></form>';
    const labels={通过:'approved',待定:'deferred',拒绝:'rejected'};
    const tally=Object.entries(confirmation.votes).map(([label,total])=>label+' '+total+' 票');
    const suggested=confirmation.suggested_decision;
    box.querySelector('p').textContent=(tally.length?'明确表态 · '+tally.join(' · '):'暂无明确表态')+
      (suggested?'。建议按「'+suggested+'」起草，请核对委员留言。':'。请结合委员留言选择结论。');
    const select=box.querySelector('select'),submit=box.querySelector('[type=submit]');
    select.value=labels[suggested]||'';
    submit.disabled=!select.value;
    select.onchange=()=>{submit.disabled=!select.value};
    function finish(value){box.close();box.remove();resolve(value)}
    box.querySelector('form').onsubmit=event=>{event.preventDefault();if(select.value)finish(select.value)};
    box.querySelector('[type=button]').onclick=()=>finish('');
    box.oncancel=event=>{event.preventDefault();finish('')};
    document.body.append(box);box.showModal();select.focus();
  });
}
async function generateDraft({source,kind,draft,preReview=false}={}){
  const button=$('#generateDraft'),template=$('#draftTemplate').value;
  if(meetingDraftBusy||button.dataset.running)return;
  // Also catch autofill or a programmatic URL change without a change event.
  if(setDraftTopic($('#draftUrl').value)!==false)return;
  const output=$('#draftOutput');
  let preview=output.value;
  if(preview&&!confirm('重新生成会替换本页的回复预览。确认继续？'))return;
  const meeting=$('#draftMeeting').value;
  if(source&&!completionSources.includes(source))return toast('起草依据已变化，请重新核对',true);
  const revision=draftTopicRevision,url=$('#draftUrl').value,supplement=$('#draftSupplement').value;
  const isCurrent=()=>revision===draftTopicRevision&&url===$('#draftUrl').value&&meeting===$('#draftMeeting').value&&
    supplement===$('#draftSupplement').value&&template===$('#draftTemplate').value&&preview===output.value;
  try{
    button.dataset.running='true';button.disabled=true;button.textContent='正在读取帖子并生成…';
    const payload={
      ...draftGenerationOptions(),template,topic_url:url,
      meeting_id:meeting,
      supplement,
      draft_matter:$('#draftMatter').value,
      draft_outcome:$('#draftOutcome').value
    };
    let choice;
    if(source){
      Object.assign(payload,{template:kind==='report'?'结项报告模板':AUTO_ROLE_TEMPLATE,
        meeting_id:source.meeting_id,resolution_index:source.resolution_index,
        resolution_fingerprint:source.resolution_fingerprint,opinion_week:source.week,
        opinion_fingerprint:source.opinion_fingerprint,notice_format:kind,draft_matter:'',draft_outcome:''});
      if(draft&&!confirm(rewriteConfirmation(draft.reply_number,draft.signer,payload.character)))return;
      choice=draft?{target_id:draft.id,target_revision:draft.revision,target_round_token:draft.round_token}:{};
    }else{
      if(!preReview)payload.manual_destination=true;
      if(meeting||preReview)payload.opinion_week=draftOpinionSourceWeek;
      else payload.standalone=true;
      choice=await chooseDraftGeneration(payload,'',isCurrent);
    }
    if(!choice||!isCurrent())return;
    $('#draftStatus').textContent='生成中';
    const submit=confirmed=>requestReplyDraft({...payload,...choice,...confirmed},isCurrent);
    let result;
    try{
      result=await submit({});
    }catch(error){
      if(!isCurrent())return;
      if(error.status===409&&error.firstPaymentConfirmation){
        const receipt=await confirmFirstPayment(error.firstPaymentConfirmation);
        if(!isCurrent())return;
        if(!receipt){$('#draftStatus').textContent='已取消起草';return}
        result=await submit({first_payment_confirmation:receipt});
      }else{
        const confirmation=error.reviewConfirmation;
        if(!confirmation)throw error;
        const outcome=await confirmCommitteeReview(confirmation);
        if(!isCurrent())return;
        if(!outcome){$('#draftStatus').textContent='已取消起草';return}
        result=await submit({draft_outcome:outcome,confirm_formal_review:true,
          opinion_fingerprint:confirmation.fingerprint});
      }
    }
    if(!isCurrent())return;
    if(!result){$('#draftStatus').textContent='已取消起草';return}
    output.value=result.content;preview=output.value;$('#draftPrompt').value=result.prompt;SparkEdits.sync();
    const original=$('#draftOpenOriginal');
    original.hidden=!result.topic_id;
    if(result.topic_id)original.href='https://talk.nervos.org/t/'+result.topic_id;
    showDraftContext(result.draft_context);
    if(choice.replace_body_only){
      try{
        const saved=await saveDraftReplacement(result,choice,isCurrent);
        if(!isCurrent())return;
        if(!saved){$('#draftStatus').textContent='未覆盖原稿，生成的正文仅保留在本页。';return}
      }catch(error){
        if(isCurrent()){
          $('#draftStatus').textContent=error.message+' 生成的正文仍保留在本页。';
          toast(error.message,true);
        }
        return;
      }
    }
    const notices=[choice.replace_body_only?'已替换所选草稿正文，已进入待审队列':'生成完成，已进入待审队列'];
    if(result.draft_context?.evidence_review?.needs_review)notices.push('存在待人工核对的内容，请查看起草依据');
    if(result.draft_context?.supplement_redacted)notices.push('已排除内部补充');
    if(result.draft_context?.writing?.warnings?.length)notices.push('请核对起草依据中的提示');
    $('#draftStatus').textContent=notices.join('。');
    if(result.draft_id||choice.replace_body_only){
      await loadReviewBadge();
      if(source&&isCurrent())await loadDraftCompletions();
      else if(choice.replace_body_only&&isCurrent())loadDraftCompletions();
    }
  }catch(e){if(isCurrent()){toast(e.message,true);$('#draftStatus').textContent=e.message}}
  finally{
    if(!isCurrent()&&revision===draftTopicRevision)$('#draftStatus').textContent='起草材料已变化，请到审阅队列核对生成结果。';
    delete button.dataset.running;button.disabled=meetingDraftBusy;updateDraftAction();
  }
}

/* ============================== 常用链接 ============================== */
function renderLinks(){$("#linkGrid").innerHTML=Object.entries(state.links||{}).map(([n,u])=>`<a class="link-card" href="${esc(u)}" target="_blank" rel="noreferrer"><strong>${esc(n)}</strong><span>${esc(u)}</span></a>`).join('')||empty('暂无链接')}

/* ============================== 知识库 ============================== */
const scopeLabels={manual:'仅人工查阅',pre_review:'原个人预审（已归档）',reply:'仅回复核对',both:'回复核对（原共用）'};
function renderScope(){
  const file=(state.knowledge||[]).find(x=>x.path===currentKnowledge);
  const select=$('#knowledgeScope');
  select.hidden=!file;select.replaceChildren();
  if(!file)return;
  for(const key of file.choices||[]){
    const option=new Option(scopeLabels[key],key);
    option.disabled=key==='pre_review';
    select.add(option);
  }
  select.value=file.scope;
  select.disabled=file.choices.length<2||!['administrator','operator'].includes(state.session.role);
  select.onchange=async()=>{
    const scope=select.value;
    try{
      await api('/api/knowledge/scope',{method:'POST',body:JSON.stringify({path:file.path,scope})});
      file.scope=scope;toast('检索范围已更新');
    }catch(error){select.value=file.scope;toast(error.message,true)}
  };
}
function renderKnowledge(){renderScope();const files=state.knowledge||[];$("#knowledgeList").innerHTML=files.map(x=>`<button data-kb="${esc(x.path)}" class="${x.path===currentKnowledge?'active':''}">${esc(x.path)}<br><small>${x.size} bytes</small></button>`).join('')||empty('未找到 knowledge 目录');$$('[data-kb]').forEach(x=>x.onclick=()=>loadKnowledge(x.dataset.kb));$("#toneContent").value=state.tone||'';$("#characterGrid").innerHTML=(state.characters||[]).map((x,i)=>`<article class="card"><label><input class="character-enabled" data-i="${i}" type="checkbox" ${x.enabled?'checked':''}> ${esc(x.display_name||x.name)} 可手动选择</label><p>${esc(x.description||'')}</p><details><summary>人物档案</summary><textarea class="character-content medium" data-i="${i}">${esc(x.content||'')}</textarea></details></article>`).join('')||empty('暂无人物角色')}
async function loadKnowledge(path){try{const v=await api(`/api/knowledge?path=${encodeURIComponent(path)}`);currentKnowledge=path;$("#knowledgeTitle").textContent=path;$("#knowledgeContent").value=v.content;renderKnowledge()}catch(e){toast(e.message,true)}}
async function ensureKbChunks(){if(kbChunks.length)return renderKbChunks();try{const idx=await api('/api/knowledge/index');const tags=(idx.tags||[]).map(x=>x.tag);const cur=$("#kbTagFilter").value;$("#kbTagFilter").innerHTML='<option value="">全部标签</option>'+tags.map(t=>`<option>${esc(t)}</option>`).join('');if(cur)$("#kbTagFilter").value=cur;const v=await api('/api/knowledge/chunks');kbChunks=v.chunks||[];renderKbChunks()}catch(e){toast(e.message,true)}}
function renderKbChunks(){const tag=$("#kbTagFilter").value;const rows=kbChunks.filter(c=>!tag||(c.tags||[]).includes(tag));$("#kbChunkList").innerHTML=rows.map(c=>`<button data-chunk="${esc(c.id)}">${esc(c.heading||c.id)}<br><small>${esc(c.file)} · ${c.chars} 字 · ${(c.tags||[]).join(', ')}</small></button>`).join('')||empty('没有匹配的知识块');$$('[data-chunk]').forEach(x=>x.onclick=()=>loadChunk(x.dataset.chunk))}
async function loadChunk(id){try{const v=await api(`/api/knowledge/chunks?id=${encodeURIComponent(id)}`);$("#kbChunkTitle").textContent=v.heading||v.id;$("#kbChunkMeta").textContent=`${v.file} · ${(v.tags||[]).join(', ')}`;$("#kbChunkContent").value=v.content||''}catch(e){toast(e.message,true)}}
async function rebuildIndex(){try{const v=await api('/api/knowledge/rebuild',{method:'POST',body:'{}'});kbChunks=[];await ensureKbChunks();toast(v.returncode===0?`索引重建完成\n${v.stdout||''}`:`索引重建失败\n${v.stderr||''}`,v.returncode!==0)}catch(e){toast(e.message,true)}}

/* ============================== 会议纪要 ============================== */
function resolutionChoices(phase){
  const options=MinutesTable.decisionOptions(phase);
  if(options.includes('通过评审'))options.push('通过评审 + 同意拨款');
  return options;
}
let recordRequest=0,agendaFilter='';
function recordFor(topic,week){
  return (state?.records||[]).find(row=>row.topic_id===String(topic)&&row.week===week);
}
async function refreshRecords(view){
  if(!state||isGuest())return;
  const ticket=++recordRequest,owner=state,currentSession=captureReadSession();
  try{
    const result=await api('/api/business-records');
    if(ticket!==recordRequest||state!==owner||!currentSession())return;
    state.records=result.records;
    if(result.agenda){
      state.agenda=result.agenda;
      currentAgendaWeek=result.agenda.week;
    }
    if(view==='meetings'){
      state.meetings=result.meetings;
      state.meeting_revisions=result.meeting_revisions;
      state.meetings_revision=result.meetings_revision;
      state.weeks=result.weeks;
      state.can_confirm_week=result.can_confirm_week;
      renderMeetings(true);
    }
    if(view==='tasks')renderRecordTasks();
    if(view==='meeting-items')renderMeetingItems();
  }catch(error){toast('业务记录读取失败 · '+error.message,true)}
}
function draftProgress(d){
  return d.modified||d.unresolved||d.reasons.length?'待复核':d.count===3?'全员已审阅':d.count?'审阅中':'待审阅';
}
function currentDecisionReply(d){
  return !d.first_notice&&!d.standalone&&!d.prior_round;
}
function recordStatus(r){
  if(!r)return ['待评审'];
  const tags=[];
  if(r.alerts.length||r.warning)tags.push('待复核');
  if(r.new_floors?.length)tags.push('申请人新回复');
  const drafts=r.drafts.filter(currentDecisionReply),published=r.publications.some(currentDecisionReply)||r.prior_publication;
  if(published)tags.push('已发布');
  if(r.drafts.some(d=>d.first_notice&&!d.floor))tags.push('首款通知已起草');
  for(const d of drafts)if(!d.floor&&!tags.includes(draftProgress(d)))tags.push(draftProgress(d));
  const result=r.formal[0]?.outcome||r.weekly_resolution?.decision;
  if(r.followup_deferred)tags.push('已暂缓');
  if(result==='暂无沟通')tags.push('无需回复');
  else if(!drafts.length&&(result==='待定论'||r.needs_reply&&!result))tags.push('待回复');
  else if(r.followup_deferred||r.terminal_stage)return tags;
  else if(!result&&r.execution?.quiet&&!r.execution.manual&&!r.opinions?.length)tags.push('无需回复');
  else if(r.requires_discussion&&!r.formal.length)tags.push('待讨论');
  else if(r.since&&['pending','in_progress'].includes(r.phase)&&!drafts.some(d=>d.created_at>=r.since))
    tags.push(r.majority?'多数意见 · '+r.majority:Object.keys(r.votes).length>1?'待讨论':'待评审');
  else if(!drafts.length&&!published)
    tags.push(r.carried_outcome?'沿用上轮结论':r.outcome||r.formal.length?'已决议未起草':Object.keys(r.votes).length>1?'待讨论':'待评审');
  return tags;
}
function agendaNotice(item,record){
  const optional=item?.review_optional??record?.review_optional;
  const label=(item?.agenda_label??record?.agenda_label)||(optional?'可选评审':'');
  const hint=(item?.agenda_hint??record?.agenda_hint)||
    (label==='立项跟进'?'核对资助条件、收款钱包、约定更新时间和首款发放记录。':'');
  return {optional,label,hint};
}
function agendaTags(item,record){
  const {optional,label}=agendaNotice(item,record);
  const tags=recordStatus(record).filter(tag=>!optional||tag!=='待评审');
  return label?[label,...tags.filter(tag=>tag!==label)]:tags;
}
function recordBadges(r,tags=agendaTags(null,r)){
  const result=!r?'':r.formal.length?r.formal.map(f=>f.outcome).filter(Boolean).join(' / '):r.requires_discussion?'':r.outcome||r.carried_outcome;
  const link=(n,label)=>'<a class="record-link" href="https://talk.nervos.org/t/'+esc(r.topic_id)+'/'+Number(n)+'" target="_blank" rel="noreferrer">'+label+' · '+Number(n)+' 楼 ↗</a>';
  return (result?'<span class="tag">'+esc(result)+'</span> ':'')+
    (r?.publications||[]).map(p=>link(p.floor,separateReplyLabel(p)||(p.prior_round?'此前回复':'已发布'))).join(' ')+
    (r?.pending_timeout?.request_floor?link(r.pending_timeout.request_floor,'补充要求'):'')+
    (r?.new_floors||[]).map(n=>link(n,'申请人回复')).join(' ')+
    tags.filter(t=>!['已发布','申请人新回复'].includes(t)).map(t=>{
      const n=(r?.drafts||[]).filter(d=>currentDecisionReply(d)&&!d.floor&&draftProgress(d)===t).length;
      return ' <span class="tag'+(t==='立项跟进'||t.includes('两个月无回复')||t.startsWith('超时 ·')?' mi-onboarding':'')+'">'+esc(t)+(n>1?' '+n:'')+'</span>';
    }).join('');
}
function opinionLines(items){
  return items.map(v=>v.username+' · '+voteLabel(v)+' · '+fmtDate(v.updated_at)+'　'+(v.note||'')).join('\n');
}
function historyText(r){
  return [
    r.origin_week?'沿用 '+reviewWeekLabel(r.origin_week)+' 的决议，本周不重复起草':'',
    r.project?.current_status?'当前状态 · '+r.project.current_status:'',
    r.project?.proposed_amount!=null?'拟资助金额 · '+r.project.proposed_amount+' · '+(r.project.proposed_amount_source||'项目追踪'):'',
    r.project?.actual_amount!=null?'实际资助金额 · '+r.project.actual_amount+' · '+(r.project.actual_amount_source||'项目追踪'):'',
    ...(tallyLabel(r)?['本轮计票 · '+tallyLabel(r)]:[]),
    ...r.alerts.map(a=>'⚠ '+a),r.warning||'',
    ...(r.past_rounds||[]).map(old=>old.reason+' · '+fmtDate(old.ended)+'\n'+opinionLines(old.items)),
    r.opinions?.length&&!r.history.some(h=>JSON.stringify(h.opinions)===JSON.stringify(r.opinions))
      ?'会前意见\n'+opinionLines(r.opinions):'',
    ...r.history.slice().reverse().map((entry,i)=>[
      (i?'历史记录':'线上评审')+' · '+(entry.outcome||'待复核')+' · '+fmtDate(entry.at),
      entry.summary?'纪要摘要（供核对）\n'+entry.summary:'',
      ...entry.opinions.map(v=>v.username+' · '+voteLabel(v)+'　'+(v.note||''))
    ].filter(Boolean).join('\n')),
    ...r.formal.map(f=>[f.date,'会议决议',f.outcome,f.note,f.budget].filter(Boolean).join(' · ')),
    ...r.drafts.map(d=>(separateReplyLabel(d)||'回复')+' #'+d.number+' · '+(d.floor?'第 '+d.floor+' 楼':draftProgress(d)+' '+d.count+'/3')),
    ...r.publications.map(p=>'发布于 '+fmtDate(p.date)+' https://talk.nervos.org/t/'+r.topic_id+'/'+p.floor)
  ].filter(Boolean).join('\n\n');
}
function recordDetails(r){
  return '<details class="record-detail"><summary>'+esc(r.title)+' · '+esc(r.week)+' · '+esc(r.formal.length?'会议决议优先':r.requires_discussion?'待讨论':r.outcome||'查看记录')+'</summary>'+
    recordBadges(r)+'<div class="pre-wrap muted">'+esc(historyText(r))+'</div></details>';
}
function renderMeetingEditor(m,preserve=false){
  $('#draftWeeklyMinutes').hidden=!$('#weeklyPanel').hidden||!m.automatic||!m.resolutions?.length||state.session?.role==='viewer';
  $('#saveMeeting').textContent=m.automatic?'另存为手动纪要':'保存会议';
  $('#deleteMeeting').disabled=!!m.automatic;
  $('#refreshResPosts').disabled=!!m.automatic;
  if(preserve)return;
  // Keep this token with the displayed inputs, even if state is refreshed behind the editor.
  $('#meetingEditor').sourceRevision=state.meeting_revisions?.[m.id];
  $('#meetingDate').value=m.date||'';
  $('#meetingTitle').value=m.title||'';
  renderResolutionRows(m);
  globalThis.SparkMinutes?.loaded();
  renderDraftOptions();
}
function renderRecordTasks(){
  const rows=(state.records||[]).filter(r=>r.tasks.length);
  const el=$('#recordTasks');
  el.hidden=!rows.length;
  el.innerHTML='<summary>联络员待办 · '+rows.reduce((n,r)=>n+r.tasks.length,0)+' 项（委员会共用，按业务状态自动更新）</summary>'+
    rows.map(r=>'<div class="record-detail">'+r.tasks.map(t=>'<button data-finish-record="'+esc(r.task_keys[t])+'">标记已处理 · '+esc(t)+'</button>').join(' ')+recordDetails(r)+'</div>').join('');
  for(const button of el.querySelectorAll('[data-finish-record]')){
    button.disabled=state.session.role==='viewer';
    button.onclick=async()=>{
      const key=button.dataset.finishRecord;
      const row=rows.find(r=>r.tasks.some(t=>r.task_keys[t]===key));
      const task=row.tasks.find(t=>row.task_keys[t]===key);
      const project=[row.title,'#'+row.topic_id,row.week+' 周'].filter(Boolean).join(' · ');
      if(!confirm(`把「${task}」标记为已处理？\n${project}\n\n这条提醒由委员会成员共用，关闭后其他人也看不到，页面上不能撤回。\n只关闭提醒，不更改决议、付款或发布记录。`))return;
      button.disabled=true;
      try{
        await api('/api/business-records/complete',{method:'POST',body:JSON.stringify({key})});
        button.textContent='已关闭 · '+task;
        toast('共用提醒已关闭，其他成员刷新后也不再显示。');
        await refreshRecords('tasks');
      }catch(error){button.disabled=false;toast(error.message,true)}
    };
  }
}
function renderProgress(seen){
  const el=$('#recordProgress');
  const stats=new Map([['',seen.size]]);
  for(const tags of seen.values())for(const key of tags)stats.set(key,(stats.get(key)||0)+1);
  if(agendaFilter&&!stats.has(agendaFilter))stats.set(agendaFilter,0);
  el.replaceChildren();
  for(const [key,count] of stats){
    const button=document.createElement('button');
    button.type='button';button.textContent=(key||'全部项目')+' '+count;
    button.classList.toggle('active',key===agendaFilter);
    button.onclick=()=>{agendaFilter=key;renderMeetingItems()};
    el.append(button);
  }
}
// Older responses without a liaison capability permit local drafting only.
function canDraftMinutes(){
  const role=state?.session?.role;
  return !!role&&role!=='viewer'&&role!=='guest';
}
function canEditMinutes(){
  return canDraftMinutes()&&state.can_confirm_week===true;
}
function renderMeetingActions(busy=false){
  const canEdit=canEditMinutes(),canDraft=canDraftMinutes();
  $('#newMeeting').textContent=canEdit?'＋ 新建手动纪要':'＋ 草拟纪要';
  $('#importMeetingText').textContent=canEdit?'📥 导入纪要文本':'解析纪要文本';
  for(const id of ['newMeeting','importMeetingText'])$('#'+id).disabled=busy||!canDraft;
  $('#importMeetings').hidden=!canEdit;
  $('#importMeetings').disabled=busy||!canEdit;
  if(!canEdit)$('#meetingEditor').hidden=true;
}
function renderMeetings(preserveEditor=false){
  if(Array.isArray(state.weeks)&&globalThis.SparkMinutes?.render&&globalThis.MinutesTable){
    return SparkMinutes.render(preserveEditor);
  }
  renderMeetingActions();
  $('#meetingEditor').hidden=!canEditMinutes();
  const selected=currentMeeting,meetings=state.meetings||[];
  const m=meetings.find(x=>String(x.id)===String(selected))||meetings[0]||{};
  currentMeeting=m.id??'';
  $("#meetingList").innerHTML=meetings.slice().sort((a,b)=>String(b.date).localeCompare(String(a.date))).map(x=>`<button data-meeting="${esc(x.id)}" class="${String(x.id)===String(currentMeeting)?'active':''}">${esc(x.date)}<br><strong>${esc(x.title)}</strong><br><small>${(x.resolutions||[]).length} 项会议决议 · ${(x.async_entries||[]).length} 项线上评审</small></button>`).join('')||empty('暂无会议');
  $$('[data-meeting]').forEach(x=>x.onclick=()=>{currentMeeting=x.dataset.meeting;renderMeetings()});
  renderMeetingEditor(m,preserveEditor&&m.id!=null&&String(selected)===String(m.id)&&
    (!m.automatic||globalThis.SparkMinutes?.editing()));
}
function renderResolutionRows(m){const rows=(m.resolutions||[]);$("#resolutionRows").innerHTML=rows.map((r,i)=>`<div class="res-row" data-i="${i}"><button type="button" class="res-remove danger" title="从原纪要移除本条，保存后生效" aria-label="移除第 ${i+1} 条决议">×</button><input class="res-project" data-i="${i}" value="${esc(r.project||'')}" placeholder="项目名称"><select class="res-decision" data-i="${i}">${[...new Set([r.decision||'',...resolutionChoices(r.weekly_phase)])].map(d=>`<option value="${esc(d)}">${esc(d||'未决')}</option>`).join('')}</select><input class="res-round" data-i="${i}" value="${esc(r.round||'')}" placeholder="轮次" title="轮次"><input class="res-budget" data-i="${i}" value="${esc(r.budget||'')}" placeholder="预算" title="预算"><textarea class="res-note" rows="1" data-i="${i}" placeholder="备注" title="备注">${esc(r.note||'')}</textarea><input class="res-main" data-i="${i}" value="${esc(r.main_post_url||'')}" placeholder="主帖 URL" title="主帖 URL"><span class="res-talk"><input class="res-talk-url" data-i="${i}" value="${esc(r.talk_url||'')}" placeholder="关联帖 URL" title="关联帖 URL"><button class="res-fetch" data-i="${i}" title="获取 Talk 帖子内容并保存到本地">📎</button>${r.talk_file?`<small class="muted" title="${esc(r.talk_file)}">已存</small>`:''}</span></div>`).join('')||'<p class="muted">暂无决议，点击「➕ 添加决议」或「📥 导入纪要文本」</p>';
  // Keep the provenance of the row shown in this editor, even after a background refresh.
  $$('#resolutionRows .res-row').forEach((row,i)=>{
    row.originalResolution=rows[i];
    if(rows[i].review_scene){
      row.querySelector('.res-decision').disabled=true;
      row.querySelector('.res-budget').readOnly=true;
    }
    row.querySelector('.res-remove').onclick=()=>{
      row.remove();
      $('#resolutionRows').dispatchEvent(new Event('input',{bubbles:true}));
    };
    row.querySelector('.res-fetch').disabled=!!m.automatic;
    row.querySelector('.res-fetch').onclick=()=>fetchTalkLink(i);
    const edit=document.createElement('button');
    edit.type='button';
    edit.className='res-options';
    edit.setAttribute('aria-haspopup','dialog');
    row.append(edit);
    function updateOptions(){
      const r=readResolution(row);
      edit.hidden=!r.review_scene&&!['拒绝','通过评审','未通过评审','通过评审 + 同意拨款','同意拨款','提醒更新','完成','关闭'].includes(r.decision);
      edit.textContent=['编辑回复选项',MinutesTable.decisionLabel(r),MinutesTable.replyLabel(r)].filter(Boolean).join(' · ');
    }
    updateOptions();
    function resetInvitation(){
      row.resetInvitation=true;
      updateOptions();
    }
    row.querySelector('.res-decision').onchange=()=>{
      row.querySelector('.res-budget').value='';
      resetInvitation();
    };
    row.querySelector('.res-main').onchange=resetInvitation;
    row.querySelector('.res-round').onchange=resetInvitation;
    edit.onclick=()=>MinutesTable.editResolution(readResolution(row),{
      title:'编辑原始决议',saveText:'暂存修改',
      onSave:async changes=>{
        const original=readResolution(row);
        if(changes.main_post_url!==original.main_post_url)delete original.weekly_phase;
        if(changes.decision!=='拒绝'){
          delete original.resubmission;
          delete changes.resubmission;
        }else if(changes.main_post_url!==original.main_post_url||changes.round!==original.round){
          if(changes.resubmission==='allow')throw Error('请先保存主帖和轮次变更，再确认是否邀请重提');
          changes.resubmission='unspecified';
        }
        if(changes.talk_url!==original.talk_url)delete original.talk_file;
        const resolutions=$$('#resolutionRows .res-row').map(item=>item===row?{...original,...changes}:readResolution(item));
        renderResolutionRows({...m,resolutions});
        $('#resolutionRows').dispatchEvent(new Event('input',{bubbles:true}));
      }
    });
  });
}
function readResolution(row){
  const original=row.originalResolution;
  const read=key=>row.querySelector('.res-'+key).value.trim();
  const r={project:read('project'),decision:read('decision'),round:read('round'),budget:read('budget'),
    note:read('note'),main_post_url:read('main'),talk_url:read('talk-url')};
  if(original && r.main_post_url===(original.main_post_url||'')){
    if(original.weekly_phase)r.weekly_phase=original.weekly_phase;
    if(r.decision===original.decision){
      for(const key of MinutesTable.replyKeys)if(original[key])r[key]=original[key];
    }
  }
  if(original?.talk_file&&r.talk_url===original.talk_url)r.talk_file=original.talk_file;
  if(r.decision==='拒绝'&&(row.resetInvitation||original?.decision!=='拒绝'||
      r.main_post_url!==(original?.main_post_url||'')||r.round!==(original?.round||''))){
    r.resubmission='unspecified';
  }
  return r;
}
function collectResolutions(){
  return $$('#resolutionRows .res-row').map(readResolution).filter(r=>r.project);
}
function addResolutionRow(){
  const m=(state.meetings||[]).find(x=>String(x.id)===String(currentMeeting));
  if(!m)return toast('请先新建或选择会议',true);
  renderResolutionRows({...m,resolutions:[...collectResolutions(),{project:'',decision:'待定'}]});
  $$('#resolutionRows .res-project').at(-1)?.focus();
}
function originalMeetingRevision(){return $('#meetingEditor').sourceRevision}
function meetingError(error){
  if(error.status===409)$('#weeklyMessage').textContent=error.message;
  toast(error.message,true);
}
async function fetchTalkLink(index){
  if(!canEditMinutes())return;
  if(globalThis.SparkMinutes?.editing())return toast('请先保存原纪要的修改',true);
  if(!currentMeeting)return;
  const url=collectResolutions()[index]?.talk_url||prompt('输入 Talk 帖子 URL');
  if(!url)return;
  try{
    const body=JSON.stringify({index,url,revision:originalMeetingRevision()});
    const v=await api(`/api/meetings/${currentMeeting}/link-talk`,{method:'POST',body});
    toast(`已获取并保存：${v.file}`);await load();
  }catch(error){meetingError(error)}
}
async function refreshResPosts(){
  if(!canEditMinutes())return;
  if(globalThis.SparkMinutes?.editing())return toast('请先保存原纪要的修改',true);
  if(!currentMeeting)return toast('请先选择会议',true);
  try{
    const body=JSON.stringify({revision:originalMeetingRevision()});
    const v=await api(`/api/meetings/${currentMeeting}/refresh-posts`,{method:'POST',body});
    toast(`已重新匹配主帖 ${v.matched}/${v.total}`);await load();
  }catch(error){meetingError(error)}
}
function meetingPayload(){
  return {date:$("#meetingDate").value,title:$("#meetingTitle").value,resolutions:collectResolutions()};
}
// Keep user text literal in Markdown tables. A project name can itself contain
// a vertical bar, and a note can contain line breaks or pasted HTML.
function minutesCell(value){
  return String(value??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
    .replace(/[\\|`*\[\]~]/g,'\\$&').replace(/\r\n?|\n/g,'<br>');
}
function minutesLink(value){
  if(!value)return '';
  const url=String(value).trim();
  return /^https?:\/\/[^\s<>|\\]+$/i.test(url)?'<'+url+'>':minutesCell(url);
}
function resolutionMarkdown(rows,decisionText=row=>row.decision){
  const lines=['| 项目 | 决议 | 轮次 | 金额或比例 | 备注 | 帖子 |','| --- | --- | --- | --- | --- | --- |'];
  for(const row of rows){
    const cells=[row.project,decisionText(row),row.round,row.budget,row.note].map(minutesCell);
    const reply=MinutesTable.recordedReply(row);
    if(reply)cells[1]+='<br>'+minutesCell(reply);
    cells.push([row.main_post_url,row.talk_url].filter(Boolean).map(minutesLink).join('<br>'));
    lines.push('| '+cells.join(' | ')+' |');
  }
  return lines.join('\n');
}
function meetingMarkdown(m,level=1){
  const heading='#'.repeat(level);
  const lines=[heading+' '+minutesCell(m.title||'委员会会议'),'','日期：'+minutesCell(m.date)];
  if(m.meet_link)lines.push('Meet：'+minutesLink(m.meet_link));
  if(m.talk_topic_url)lines.push('Talk：'+minutesLink(m.talk_topic_url));
  if(m.resolutions?.length)lines.push('',heading+'# 决议','',resolutionMarkdown(m.resolutions));
  if(m.async_entries?.length){
    lines.push('',heading+'# 委员评审记录');
    for(const r of m.async_entries)lines.push('',heading+'## '+minutesCell(r.title),'',minutesCell(r.outcome||'待复核'),'',
      minutesCell(r.summary||'详见工作台内部评审记录'));
  }
  if(m.ai_summary)lines.push('',heading+'# AI 总结','',minutesCell(m.ai_summary));
  if(m.transcript)lines.push('',heading+'# 转写文本','',minutesCell(m.transcript));
  return lines.join('\n');
}
function downloadMinutes(text,filename){
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob([text],{type:'text/markdown;charset=utf-8'}));
  a.download=filename;
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),60000);
}
function exportMeetingMd(){
  const week=globalThis.SparkMinutes?.currentWeek?.();
  if(week)return SparkMinutes.exportWeek(week);
  const m=(state.meetings||[]).find(x=>String(x.id)===String(currentMeeting));
  if(!m)return toast('请先选择会议',true);
  downloadMinutes(meetingMarkdown(m)+'\n','internal-meeting-'+(m.date||'unknown')+'.md');
}
function openMeetingDialog(manual=false){
  if(!canDraftMinutes())return;
  if(globalThis.SparkMinutes?.editing())return toast('请先保存或放弃原纪要的修改。',true);
  const draftOnly=!canEditMinutes();
  const dialog=$('#importMeetingDialog'),fields=dialog.querySelector('fieldset');
  const raw=$('#importMeetingRaw'),status=$('#importStatus'),preview=$('#importPreview');
  const date=$('#importDate'),title=$('#importTitle'),list=$('#importResolutions');
  const save=$('#confirmImportMeeting'),regex=$('#parseRegex'),ai=$('#parseAi');
  $('#importHeading').textContent=draftOnly?(manual?'草拟纪要':'解析纪要文本'):(manual?'新建手动纪要':'导入会议纪要文本');
  $('#minutesDraftHint').hidden=!draftOnly;
  $('#importTextFields').hidden=manual;
  save.textContent=draftOnly?'下载本地草案 (.md)':(manual?'保存纪要':'确认导入');
  const today=new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const coverage=$('#importCoverage'),partial=$('#acceptPartialImport');
  let version=0,rows=null,tail=0;
  function countText(){
    const total=Array.from(raw.value.trim()).length, over=total>8000;
    $('#partialImportOption').hidden=!over;
    coverage.classList.toggle('ct-warning',over);
    coverage.textContent=total+' 字 · '+(over?'AI 只读取前 8000 字，末尾 '+(total-8000)+' 字不会解析。可用正则解析全文或分段导入。':'AI 单次上限 8000 字，正则解析全文。');
    ai.disabled=over&&!partial.checked;
    return total;
  }
  function clearPreview(){
    // A late AI result must belong to the text still in the open dialog.
    version++;
    rows=null;tail=0;
    preview.hidden=save.disabled=true;
    regex.disabled=false;countText();
    status.textContent=date.value=title.value='';
    list.replaceChildren();
  }
  function previewRow(row,index){
    const item=document.createElement('div'),summary=document.createElement('div');
    const edit=document.createElement('button');
    edit.type='button';
    edit.textContent='编辑';
    edit.setAttribute('aria-haspopup','dialog');
    function update(){
      const label=[row.project||'未命名项目',MinutesTable.decisionLabel(row),MinutesTable.replyLabel(row),row.budget]
        .filter(Boolean).join(' · ');
      edit.setAttribute('aria-label','编辑第 '+(index+1)+' 条决议 · '+(row.project||'未命名项目'));
      summary.innerHTML='<strong>'+esc(index+1+'. '+label)+'</strong><div class="wm-summary">'+esc(row.note)+'</div>';
    }
    update();
    edit.onclick=()=>MinutesTable.editResolution(row,{
      title:manual?'编辑手动决议':'编辑导入决议',saveText:'暂存修改',
      onSave:async changes=>{Object.assign(row,changes);update();SparkEdits.stage(dialog)}
    });
    item.append(summary,edit);
    return item;
  }
  async function parse(mode){
    const text=raw.value.trim();
    clearPreview();
    if(!text){status.textContent='请先粘贴会议纪要文本。';raw.focus();return}
    const limited=mode==='ai'&&countText()>8000;
    if(limited&&!partial.checked)return;
    const request=version;
    regex.disabled=ai.disabled=true;
    status.textContent='解析中…';
    try{
      const response=await api('/api/meetings/parse',{method:'POST',body:JSON.stringify({text,mode,...(limited?{allow_partial:true}:{})})});
      if(request!==version||!dialog.open||raw.value.trim()!==text)return;
      const {parsed}=response;
      tail=limited?Array.from(text).length-8000:0;
      if(response.truncated!==undefined && Boolean(response.truncated)!==Boolean(tail))throw Error('实际解析范围有变化，请重新核对原文。');
      // Only deterministic section headings supply phase hints. Never import stored file paths.
      const keys=['project','decision','round','budget','note','main_post_url','talk_url'];
      const resolutions=(parsed.resolutions||[]).map(row=>{
        const value=Object.fromEntries(keys.map(key=>[key,String(row[key]??'')]));
        if(mode==='regex'&&['in_progress','pending','pre_review','submitted'].includes(row.weekly_phase))
          value.weekly_phase=row.weekly_phase;
        return value;
      });
      list.replaceChildren(...resolutions.map(previewRow));
      date.value=parsed.date||today;
      title.value=parsed.title||'导入的会议';
      rows=resolutions;
      preview.hidden=save.disabled=false;
      status.textContent=draftOnly?'已解析 '+rows.length+' 条，可在下载前编辑或补充。':
        (rows.length?'共 '+rows.length+' 条决议，可逐条编辑，确认导入后保存。':'未识别出决议，确认后仅导入日期和标题。');
    }catch(e){
      if(request===version)status.textContent='解析失败，'+e.message;
    }finally{
      if(request===version){regex.disabled=false;countText()}
    }
  }
  $('#stageResolution').onclick=()=>MinutesTable.editResolution({},{
    title:'添加决议',saveText:'暂存决议',
    onSave:async row=>{
      list.append(previewRow(row,rows.length));
      rows.push(row);SparkEdits.stage(dialog);
      status.textContent='共 '+rows.length+' 条决议，点击「'+save.textContent+'」'+(draftOnly?'下载。':'后保存。');
    }
  });
  save.onclick=async()=>{
    if(!rows||fields.disabled||!date.reportValidity()||!title.reportValidity())return;
    if(!title.value.trim()){status.textContent='请填写会议标题。';title.focus();return}
    if(tail&&!confirm('只解析了前 8000 字，末尾 '+tail+' 字未交给 AI。确认已自行核对遗漏，仍要继续？'))return;
    const data={date:date.value,title:title.value.trim(),resolutions:rows};
    if(draftOnly){
      downloadMinutes('# 纪要草案（未经确认，不能作为正式决议或资金依据）\n\n'+meetingMarkdown(data,2)+'\n',
        'minutes-draft-'+data.date+'.md');
      status.textContent='请核对本地下载的草案。工作台中的纪要和资金记录均未改变。';
      SparkEdits.resetDialog(dialog);
      return;
    }
    if(!canEditMinutes()){status.textContent='当前账号无法保存正式纪要，请保留输入并联系联络员。';return}
    fields.disabled=true;
    try{
      const m=await api('/api/meetings',{method:'POST',body:JSON.stringify(data)});
      currentMeeting=m.id;globalThis.SparkMinutes?.loaded();
    }catch(e){
      status.textContent='保存失败，'+e.message;
      return;
    }finally{fields.disabled=false}
    dialog.close();
    try{
      await load();
      toast((manual?'已保存手动纪要「':'已导入会议纪要「')+data.title+'」，共 '+data.resolutions.length+' 条决议');
    }catch(e){toast('会议已保存，请刷新纪要。'+e.message,true)}
  };
  regex.onclick=()=>parse('regex');
  ai.onclick=()=>parse('ai');
  partial.checked=false;partial.onchange=clearPreview;
  raw.oninput=()=>{partial.checked=false;clearPreview()};
  $('#cancelImportMeeting').onclick=()=>dialog.close();
  dialog.oncancel=event=>{if(fields.disabled)event.preventDefault()};
  dialog.onclose=()=>{raw.value='';clearPreview()};
  clearPreview();
  if(manual){
    date.value=today;title.value='委员会会议';
    rows=[];preview.hidden=save.disabled=false;
  }
  dialog.showModal();
  if(manual)title.select();
}

/* ============================== 上会项目 ============================== */
let forumWeeklyAgenda=[],forumWeeklyRequest=0,meetingItemsRequest=0;
const miDetailSlot=$('#miDetailSlot'),miDetailPanel=$('#miDetail'),miDetailBody=$('#miDetailBody');
const miLayout=$('#miLayout'),miFocusButtons=$$('[data-mi-focus]');
const miLists=miLayout.querySelector('.mi-lists');
function setMiFocus(focus){
  miLayout.dataset.focus=focus;
  miLists.hidden=focus==='detail';
  miDetailSlot.hidden=focus!=='all'&&focus!=='detail';
  for(const button of miFocusButtons){
    const key=button.dataset.miFocus;
    button.setAttribute('aria-pressed',String(focus===key));
    if(key!=='all'&&key!=='detail')
      document.getElementById(button.getAttribute('aria-controls')).hidden=focus!=='all'&&focus!==key;
  }
}
for(const button of miFocusButtons){
  button.onclick=()=>setMiFocus(miLayout.dataset.focus===button.dataset.miFocus?'all':button.dataset.miFocus);
}

const miDetailHeader=$('#miDetailHeader'),miDetailTitle=$('#miDetailTitle'),miDetailTopic=$('#miDetailTopic');
const miDetailFloat=$('#miDetailFloat'),miDetailDetached=$('#miDetailDetached'),miDetailWindowStatus=$('#miDetailWindowStatus');
let miDetailWindow=null,miPreferPictureInPicture=typeof window.documentPictureInPicture?.requestWindow==='function';
const miFollowControl=$('#miFollowControl'),miFollowToggle=$('#miFollowTalk'),miFollowStatus=$('#miFollowStatus');
const miFollowInstall=$('#miFollowInstall'),reviewFloat=$('#reviewFloat');
const miDetailFloors=$('#miDetailFloors'),miDetailsByTopic=new Map();
let miFollowAvailable=false,miWindowScoped=false,miFollowTopic=null,miDetailSelection='',miPanelVersion='';
let miKnownFloors=[];
const TALK_ORIGIN='https://talk.nervos.org';

function talkFollowMessage(type,details={}){
  window.postMessage({source:'spark-workbench',type,...details},window.location.origin);
}
function miFollowingTalk(){
  if(globalThis.SparkMeeting?.joinedHere?.()||globalThis.SparkMeeting?.locked())return false;
  return Boolean(miDetailWindow&&miFollowAvailable&&miFollowToggle.checked);
}
function updateMiFollow(){
  // Older Talk bridges report availability only.
  const status=$('#extensionStatus');
  status.textContent=miPanelVersion?'评审侧栏 v'+miPanelVersion+' 已连接':
    miFollowAvailable?'已连接 · 版本请在浏览器查看':'未检测到连接';
  status.classList.toggle('connected',miFollowAvailable);
  miFollowControl.hidden=!miDetailWindow;
  const joined=globalThis.SparkMeeting?.joinedHere?.();
  miFollowToggle.disabled=joined||!miFollowAvailable;
  miFollowInstall.hidden=miFollowAvailable;
  miFollowStatus.textContent=joined?'会议中 · 暂停个人跟随':miFollowAvailable?
    (miFollowToggle.checked?'等待切换到 Talk 帖子':'已暂停跟随'):'安装或更新扩展后刷新工作台';
  if(miFollowAvailable)talkFollowMessage('subscribe',{enabled:miFollowingTalk()});
  if(!miFollowingTalk())miFollowTopic=null;
  globalThis.SparkReviewFocus?.schedule();
  renderMiFloorLinks();
}
miFollowToggle.onchange=()=>{updateMiFollow();followReviewDraft()};
window.addEventListener('pageshow',()=>talkFollowMessage('hello'));
// A suspended extension can lose a subscription while the workbench is hidden.
// Reuse the normal handshake. Only an available bridge may subscribe again.
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden&&miDetailWindow&&miFollowToggle.checked&&!globalThis.SparkMeeting?.locked())
    talkFollowMessage('hello');
});
window.addEventListener('message',event=>{
  if(event.source!==window||event.origin!==window.location.origin||
    event.data?.source!=='spark-talk-extension')return;
  const {type,topic,request}=event.data;
  if(type==='available'||type==='unavailable'){
    miFollowAvailable=type==='available';
    miWindowScoped=miFollowAvailable&&event.data.windowScoped===true;
    if(!miFollowAvailable)miPanelVersion='';
    else if(event.data.kind==='review-panel' && typeof event.data.version==='string' &&
        /^\d{1,5}(?:\.\d{1,5}){1,3}$/.test(event.data.version))miPanelVersion=event.data.version;
    updateMiFollow();followReviewDraft();return;
  }
  if(type==='subscribed'&&event.data.enabled===true&&miFollowingTalk()){
    if(!miFollowTopic)miFollowStatus.textContent='已连接 · 等待切换到 Talk 帖子';
    return;
  }
  if(type==='failed'&&request==='open-topic'){
    setMiDetailWindowStatus('原帖定位失败，请重试或在新标签页打开楼层链接。');return;
  }
  if(type==='failed'&&request==='subscribe'){
    if(!miFollowingTalk())return;
    miFollowAvailable=false;miPanelVersion='';updateMiFollow();
    miFollowStatus.textContent='连接中断，切回工作台重连，或在工作台标签页再次点击扩展';return;
  }
  if(type!=='active-topic'||!miFollowingTalk())return;
  if(topic!=null&&(!topic||typeof topic.topicId!=='string'||!/^[1-9]\d{0,14}$/.test(topic.topicId)||
      typeof topic.floor!=='string'||!/^[1-9]\d{0,14}$/.test(topic.floor)))return;
  miFollowTopic=topic||null;
  globalThis.SparkReviewFocus?.schedule();
  applyMiFollowTopic();
  if(!miFollowTopic)followReviewDraft();
});
function handleMiTalkLink(event){
  // A direct click follows a specific floor. Only the host's automatic project
  // change may ask the extension to reuse a meeting tab for a different topic.
  if(event.defaultPrevented||event.button!==0||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
  const url=event.currentTarget.href;
  if(!url.startsWith(TALK_ORIGIN+'/t/'))return;
  if(miFollowAvailable){
    event.preventDefault();
    setMiDetailWindowStatus('');
    talkFollowMessage('open-topic',{url,floorJump:true});
    return;
  }
  if(!miDetailWindow||event.currentTarget.ownerDocument===document)return;
  event.preventDefault();
  // Open from the normal workbench tab, which can have other tabs alongside it.
  const tab=window.open('','_blank');
  if(!tab){setMiDetailWindowStatus('浏览器拦截了新标签页，请允许此站点打开弹出窗口。');return}
  tab.opener=null;
  tab.location.replace(url);
}
miDetailTopic.onclick=handleMiTalkLink;
function miFloorLink(topicId,floor,text){
  if(!TalkBrief.number(topicId)||!TalkBrief.number(floor))return document.createTextNode(text);
  const link=document.createElement('a');
  link.textContent=text;link.href=TALK_ORIGIN+'/t/'+topicId+'/'+floor;
  link.target='_blank';link.rel='noopener noreferrer';
  link.onclick=handleMiTalkLink;
  return link;
}
function appendMaterialCheck(line,topic,check){
  line.append(check.message||({review:'新材料待联络员核对',updated:'已核对本项目材料',failed:'检查失败'}[check.outcome]||'请重新检查'));
  for(const floor of check.changed_floors||[]){
    if(TalkBrief.number(floor))line.append(' ',miFloorLink(topic,floor,'#'+floor));
  }
}
function renderMiFloorLinks(){
  const topicId=miDetailBody.dataset.topic;
  const floors=miKnownFloors.map(floor=>miFloorLink(topicId,floor,'#'+floor));
  if(miFollowTopic&&miFollowingTalk()&&miFollowTopic.topicId===topicId){
    const floor=miFollowTopic.floor;
    const current=miFloorLink(topicId,floor,'当前 #'+floor);
    current.className='mi-current-floor';
    const index=miKnownFloors.indexOf(floor);
    if(index>=0)floors[index]=current;
    else floors.unshift(current);
  }
  miDetailFloors.replaceChildren(...floors);
  miDetailFloors.hidden=!floors.length;
}
function showMiTopicHeader(title,url,floors=[]){
  globalThis.SparkReader?.detach();
  miDetailDetached.querySelector('.mi-opinion-status')?.remove();
  miDetailTitle.textContent=title;
  miDetailHeader.hidden=!title&&!miDetailWindow;
  miDetailTopic.hidden=!url;
  if(url)miDetailTopic.href=url;
  if(miDetailWindow)miDetailWindow.document.title=title||'上会项目';
  miKnownFloors=floors;
  renderMiFloorLinks();
}
function showMissingCard(key,title,url,message){
  if(miDetailSelection===key)return;
  miDetailSelection=key;
  for(const key of ['topic','preReview','quick','fromReview','reviewOptional'])delete miDetailBody.dataset[key];
  showMiTopicHeader(title,url);
  miDetailBody.textContent=message;
  miDetailPanel.scrollTop=0;
}

// Automatic navigation must not strand a local edit in an earlier review round.
function miFollowBlocked(){
  if(miDetailBody.ownerDocument.querySelector('.mi-matter-dialog[open]')){
    miFollowStatus.textContent='正在核对其他评审事项，关闭窗口后再切换帖子。';return true;
  }
  const dirty=miDetailBody.querySelector('.mi-opinion-status')?.textContent==='尚未提交';
  const speech=globalThis.SparkVoice?.busy()||miDetailBody.querySelector('.sv-polish:disabled, .sv-result:not([hidden])');
  if(!dirty&&!speech)return false;
  const message=dirty?'有未提交的意见':'语音输入或整理尚未结束';
  if(miDetailWindow)miFollowStatus.textContent=message+'，请先处理后再切换帖子或刷新。';
  else setMiDetailWindowStatus(message+'，请先处理后再重新打开项目。');
  return true;
}
// Resolve the draft's own week without changing the user's agenda filters.
function followReviewDraft(){
  if(globalThis.SparkMeeting?.locked())return false;
  if(!miDetailWindow||miFollowTopic||!$('#view-review').classList.contains('active'))return;
  if(miFollowBlocked())return;
  const draft=reviewDocument||reviewList[reviewIndex];
  const id=String(draft?.topic_id||'');
  if(!/^[1-9]\d{0,14}$/.test(id)){
    showMissingCard('draft:'+(draft?.id||'empty'),draft?.title||'审阅队列','',
      draft?'此草稿未关联论坛项目。':'当前列表没有草稿。');
    return;
  }
  const week=draft.basis?.committee_opinions?.week||draft.reply_week||reviewWeekKey(draft.created_at);
  const r=recordFor(id,week), live=miDetailsByTopic.get(id);
  const current=currentAgendaWeek||reviewWeekKey(new Date().toISOString());
  const match=live&&miDetailWeek(live.item)===week?live:null;
  const label=match?.label||MEETING_BUCKET_LABELS[r?.phase]||MEETING_BUCKET_LABELS[draft.topic_bucket]||'草稿关联项目';
  const weekly=match?.weekly||(weeklyAgendaWeek===week?forumWeeklyAgenda.find(x=>String(x.topic_id)===id):null);
  const item={...match?.item,post_id:id,detailWeek:week,title:match?.item.title||r?.title||draft.title||'Topic #'+id,
    url:TALK_ORIGIN+'/t/'+id,fromReview:true,archived:week!==current};
  const key=miSelectionKey(item,label,weekly);
  if(miDetailSelection!==key)showMiDetail(item,label,weekly);
}

function applyMiFollowTopic(){
  if(!miFollowingTalk())return;
  if(!miFollowTopic){
    miFollowStatus.textContent='等待切换到 Talk 帖子';
    renderMiFloorLinks();return;
  }
  const {topicId}=miFollowTopic;
  // A floor change within this topic must not replace the editor, disturb
  // its selection or switch a draft's historical view to the current week.
  if(miDetailBody.dataset.fromReview==='true'&&miDetailBody.dataset.topic===topicId&&
      $('#view-review').classList.contains('active')){
    miFollowStatus.textContent='正在跟随 Topic #'+topicId;
    renderMiFloorLinks();
    return;
  }
  let detail=miDetailsByTopic.get(topicId);
  // A filtered or historical project may not be in the current three columns.
  if(!detail){
    const r=(state.records||[]).find(x=>x.topic_id===topicId&&MEETING_BUCKET_LABELS[x.phase]);
    const known=draftProjects().find(x=>String(x.id)===topicId);
    if(r||known){
      const week=r?.week||currentAgendaWeek||reviewWeekKey(new Date().toISOString());
      detail={item:{title:r?.title||known?.title,post_id:topicId,url:TALK_ORIGIN+'/t/'+topicId,
        detailWeek:week,archived:true},label:MEETING_BUCKET_LABELS[r?.phase]||'项目记录',weekly:null};
    }
  }
  if(detail){
    const {item,label,weekly}=detail;
    miFollowStatus.textContent='正在跟随 Topic #'+topicId;
    if(miDetailSelection!==miSelectionKey(item,label,weekly)){
      if(miFollowBlocked()){renderMiFloorLinks();return}
      showMiDetail(item,label,weekly);
      return;
    }
  }else{
    if(miFollowBlocked()){renderMiFloorLinks();return}
    miFollowStatus.textContent='Topic #'+topicId+' 未列入本周上会项目';
    showMissingCard('unlisted:'+topicId,'Topic #'+topicId,TALK_ORIGIN+'/t/'+topicId,
      '未找到该帖的上会记录，请在项目看板核对。');
  }
  renderMiFloorLinks();
}


function updateMiDetailWindowButton(){
  reviewFloat.textContent=miDetailWindow?'收回浮窗':'项目浮窗';
  miDetailFloat.textContent=miDetailWindow?'收回浮窗':miPreferPictureInPicture?'浮窗查看':'打开独立窗口';
}
function setMiDetailWindowStatus(text){
  miDetailWindowStatus.textContent=text;
  miDetailWindowStatus.hidden=!text;
}
// The sidebar can inspect only the main tab, even when its editor is in a popup.
function syncDetachedOpinionStatus(){
  const marker=miDetailDetached.querySelector('.mi-opinion-status');
  const status=miDetailWindow&&miDetailBody.querySelector('.mi-opinion-status');
  if(status?.textContent!=='尚未提交')marker?.remove();
  else if(!marker)miDetailDetached.append(status.cloneNode(true));
}
function restoreMiDetailWindow(child){
  if(miDetailWindow!==child)return;
  const scrollTop=miDetailPanel.scrollTop;
  miDetailWindow=null;
  miDetailSlot.prepend(miDetailPanel);
  miDetailDetached.hidden=true;
  syncDetachedOpinionStatus();
  miDetailHeader.hidden=!miDetailTitle.textContent;
  miDetailPanel.scrollTop=scrollTop;
  updateMiDetailWindowButton();updateMiFollow();
}
function closeMiDetailWindow(){
  if(!miDetailWindow)return;
  const child=miDetailWindow;
  restoreMiDetailWindow(child);
  child.close();
}
async function openMiDetailWindow(){
  if(miDetailWindow){closeMiDetailWindow();return}
  if(miDetailFloat.disabled)return;
  globalThis.SparkReader?.close(false);
  reviewFloat.disabled=miDetailFloat.disabled=true;
  setMiDetailWindowStatus('');
  const usePictureInPicture=miPreferPictureInPicture;
  let child;
  try{
    if(usePictureInPicture){
      child=await window.documentPictureInPicture.requestWindow({width:440,height:680});
    }else{
      child=window.open('','_blank','popup,width=440,height=680');
      if(!child){setMiDetailWindowStatus('请允许此站点打开弹出式窗口后重试。');return}
      child.opener=null;
    }
    const childDocument=child.document;
    SparkEdits.watch(childDocument);
    childDocument.title=miDetailTitle.textContent||'上会项目';
    childDocument.documentElement.lang=document.documentElement.lang;
    childDocument.body.classList.add('mi-floating-detail');
    const styles=new child.CSSStyleSheet();
    styles.replaceSync(Array.from(document.styleSheets,sheet=>
      Array.from(sheet.cssRules,rule=>rule.cssText).join('\n')).join('\n'));
    childDocument.adoptedStyleSheets=[styles];
    const scrollTop=miDetailPanel.scrollTop;
    miDetailWindow=child;
    child.addEventListener('pagehide',()=>restoreMiDetailWindow(child),{once:true});
    child.addEventListener('focus',()=>globalThis.SparkReviewFocus?.reconnect());
    childDocument.body.append(miDetailPanel);
    miDetailPanel.scrollTop=scrollTop;
    miDetailDetached.hidden=false;
    syncDetachedOpinionStatus();
    updateMiFollow();talkFollowMessage('hello');followReviewDraft();
    if($('#view-review').classList.contains('active')){
      loadForumWeekly();loadMeetingItems();
    }
  }catch{
    if(child){
      restoreMiDetailWindow(child);
      child.close();
    }
    if($('#view-review').classList.contains('active'))toast(usePictureInPicture?'置顶浮窗未能打开，请再次点击「项目浮窗」使用独立窗口。':'请允许工作台打开弹出窗口。',true);
    if(usePictureInPicture){
      miPreferPictureInPicture=false;
      setMiDetailWindowStatus('当前浏览器未能开启置顶浮窗，可以改用独立窗口。');
    }else{
      setMiDetailWindowStatus('未能打开独立窗口，请重试。');
    }
  }finally{
    reviewFloat.disabled=miDetailFloat.disabled=false;
    updateMiDetailWindowButton();
  }
}
reviewFloat.onclick=miDetailFloat.onclick=openMiDetailWindow;
$('#miDetailRestore').onclick=closeMiDetailWindow;
window.addEventListener('pagehide',closeMiDetailWindow);
updateMiDetailWindowButton();

async function syncAgenda(){
  await api('/api/meeting-items/continuity',{method:'POST',body:'{}'});
  await refreshRecords('meeting-items');
}
async function loadMeetingItems(){
  const request=++meetingItemsRequest;
  try{
    const result=await api('/api/meeting-items?cached=1');
    if(request===meetingItemsRequest){
      lastMeetingItems=result;
      await syncAgenda();
    }
  }catch(error){if(request===meetingItemsRequest)toast('读取上会项目失败：'+error.message,true)}
}
// Existing reports still supply project cards and draft-linked historical views.
async function loadForumWeekly(){
  const request=++forumWeeklyRequest;
  try{
    const {agenda,report}=await api('/api/forum-weekly');
    if(request!==forumWeeklyRequest)return;
    forumWeeklyAgenda=(agenda||[]).filter(row=>Object.hasOwn(MEETING_BUCKET_LABELS,row.bucket));
    weeklyAgendaWeek=report?.agenda_week||(report?reviewWeekKey(report.imported_at):'');
    renderMeetingItems();
  }catch(error){
    if(request===forumWeeklyRequest)toast('读取周报失败：'+error.message,true);
  }
}

const REVIEW_TOPIC_BUCKET_LABELS={in_progress:'In-Progress',pending:'Pending',pre_review:'预审项目'};
const MEETING_BUCKET_LABELS=REVIEW_TOPIC_BUCKET_LABELS;

// The retired AI decisions are an on-demand, read-only archive. They never
// enter the active roster, counters, draft inputs or meeting order.
$('#miPreArchive').ontoggle=async event=>{
  const archive=event.currentTarget,body=$('#miPreArchiveBody');
  if(!archive.open||archive.dataset.loaded)return;
  archive.dataset.loaded='true';
  body.textContent='正在读取历史记录…';
  try{
    const {items}=await api('/api/meeting-items/pre-review');
    body.replaceChildren();
    if(!items.length)body.textContent='暂无历史预审记录';
    for(const record of items.slice().sort((a,b)=>String(b.created_at).localeCompare(String(a.created_at)))){
      const row=document.createElement('details'),heading=document.createElement('summary');
      heading.textContent=[reviewWeekLabel(record.week),record.title||'Topic #'+record.topic_id,record.outcome].join(' · ');
      const content=document.createElement('p');
      content.className='pre-wrap';content.textContent=record.analysis||record.reason||'';
      row.append(heading,content);
      if(/^[1-9]\d{0,14}$/.test(record.topic_id)){
        const link=document.createElement('a');
        link.href=TALK_ORIGIN+'/t/'+record.topic_id;link.target='_blank';link.rel='noopener noreferrer';
        link.textContent='打开原帖 ↗';row.append(link);
      }
      body.append(row);
    }
  }catch(error){
    delete archive.dataset.loaded;
    body.textContent='读取存档失败，收起后可重新打开。'+error.message;
  }
};

function meetingAgendaItems(){
  const groups={in_progress:[],pending:[],pre_review:[]};
  const projected=state?.agenda?.items;
  const cachedWeek=!projected&&lastMeetingItems?.updated_at&&reviewWeekKey(lastMeetingItems.updated_at);
  const items=projected||(cachedWeek&&cachedWeek!==currentAgendaWeek?{}:lastMeetingItems?.items)||{};
  const weeklyById=new Map();
  const phases=new Map();
  // Older workbench responses have no server projection. Use only current
  // sources, never a previous week's minutes, AI outcome or import history.
  if(!projected){
    if(weeklyAgendaWeek===currentAgendaWeek){
      for(const row of forumWeeklyAgenda)weeklyById.set(String(row.topic_id),row);
    }
    for(const r of state?.records||[]){
      if(r.week===currentAgendaWeek&&r.phase)phases.set(String(r.topic_id),r.phase);
    }
  }
  const seen=new Set();
  for(const key of Object.keys(groups)){
    const add=item=>{
      const id=String(item.post_id||'');
      if(!/^[1-9]\d{0,14}$/.test(id)||seen.has(id))return;
      const weekly=item.weekly||weeklyById.get(id);
      const phase=phases.get(id)||key;
      if(!Object.hasOwn(groups,phase))return;
      seen.add(id);
      groups[phase].push({...item,post_id:id,weekly,url:item.url||TALK_ORIGIN+'/t/'+id});
    };
    for(const item of items[key]||[])add(item);
    if(!projected){
      for(const row of weeklyById.values())if(row.bucket===key)add({title:row.title,post_id:row.topic_id});
      for(const r of state?.records||[]){
        if(r.week===currentAgendaWeek&&r.phase===key&&(!r.prior_publication||r.drafts?.length))
          add({title:r.title,post_id:r.topic_id});
      }
    }
  }
  return groups;
}

function renderMeetingItems(){
  currentAgendaWeek=state?.agenda?.week||currentAgendaWeek||reviewWeekKey(new Date().toISOString());
  $('#miAgendaWeek').textContent='素材周 · '+reviewWeekLabel(currentAgendaWeek);
  const groups=meetingAgendaItems(),seen=new Map();
  const hasItems=state?.agenda||lastMeetingItems||Object.values(groups).some(rows=>rows.length);
  miDetailsByTopic.clear();
  for(const [key,label] of Object.entries(MEETING_BUCKET_LABELS)){
    const list=groups[key];
    const record=item=>recordFor(item.post_id,item.review_week||currentAgendaWeek);
    for(const item of list){
      seen.set(item.post_id,agendaTags(item,record(item)));
      miDetailsByTopic.set(item.post_id,{item,label,weekly:item.weekly});
    }
    const shown=list.filter(item=>!agendaFilter||seen.get(item.post_id).includes(agendaFilter));
    const pane=$('#mi-'+key);
    pane.replaceChildren();$('#miCount-'+key).textContent=hasItems?'('+shown.length+')':'';
    const makeRow=item=>{
      const {url,weekly}=item;
      const row=document.createElement('button');row.type='button';row.className='mi-item';row.dataset.topic=String(item.post_id||'');
      const title=document.createElement('strong');
      title.textContent=(item.overdue_7d&&!item.execution?'[超7天] ':'')+(item.irrelevant_mark||'')+item.title;
      const summary=document.createElement('small');
      summary.textContent=
        [globalThis.MinutesTable?.sceneNames?.[item.execution?.scene],item.execution?.recommendation,
          item.author,weekly?'本期周报':'',item.ai_summary||weekly?.entries?.[0]?.summary?.slice(0,90)]
          .filter(Boolean).join(' · ');
      row.append(title,summary);
      const data=record(item);
      OpinionDrafts.mark(title,row.dataset.topic,item.review_week||currentAgendaWeek,data?.round_number);
      if(item.review_week||item.review_change){
        const period=document.createElement('small');
        period.textContent=item.review_week?'继续评审 · '+reviewWeekLabel(item.review_week):item.review_change;
        row.append(period);
      }
      if(data?.opinions?.some(v=>v.origin_week)){
        const hint=document.createElement('small');
        hint.textContent='沿用此前评审 · '+data.opinions.filter(v=>v.origin_week).length+' 条意见';row.append(hint);
      }
      if(data||item.agenda_label||item.review_optional){
        const badges=document.createElement('span');badges.className='record-badges';
        badges.innerHTML=recordBadges(data,seen.get(item.post_id));
        for(const link of badges.querySelectorAll('a')){
          link.onclick=e=>{e.stopPropagation();handleMiTalkLink(e)};
          link.ondblclick=e=>e.stopPropagation();
        }
        row.append(badges);
      }
      row.onclick=()=>{
        showMiDetail(item,label,weekly);
        if(!miDetailWindow){
          if(miLayout.dataset.focus!=='all'){
            setMiFocus('detail');
            miFocusButtons.find(button=>button.dataset.miFocus==='detail').focus({preventScroll:true});
          }else if(window.matchMedia('(max-width:1200px)').matches)
            miDetailSlot.scrollIntoView({block:'start'});
        }
      };
      row.ondblclick=()=>{if(url)window.open(url,'_blank','noopener')};
      return row;
    };
    if(shown.length){
      pane.append(...shown.map(makeRow));
    }else if(hasItems){
      const empty=document.createElement('p');empty.className='muted mi-empty';empty.textContent='暂无项目';pane.append(empty);
    }
  }
  renderProgress(seen);
  const status=$('#miStatus');
  status.textContent=lastMeetingItems?.message||(lastMeetingItems?.updated_at?'最后分析：'+fmtDate(lastMeetingItems.updated_at):'');
  const pending=Object.entries(lastMeetingItems?.checks||{}).filter(([topic,check])=>
    check.outcome!=='updated'&&TalkBrief.number(topic));
  if(pending.length){
    const list=document.createElement('span');
    if(pending.length>2){
      const toggle=document.createElement('button');
      toggle.type='button';toggle.setAttribute('aria-expanded','false');
      list.hidden=true;toggle.textContent='查看本次检查明细';
      toggle.onclick=()=>{
        list.hidden=!list.hidden;
        toggle.textContent=list.hidden?'查看本次检查明细':'收起检查明细';
        toggle.setAttribute('aria-expanded',String(!list.hidden));
      };
      status.append(' ',toggle);
    }
    for(const [topic,check] of pending){
      const title=miDetailsByTopic.get(topic)?.item.title;
      list.append(document.createElement('br'),title?title+' #'+topic+' ':'项目 #'+topic+' ');
      appendMaterialCheck(list,topic,check);
    }
    status.append(list);
  }
  if(miFollowTopic)applyMiFollowTopic();else followReviewDraft();
}
async function openExecutionSettings(doc,topic,refresh){
  const endpoint='/api/execution-settings';
  const dialog=doc.createElement('dialog');
  dialog.className='comment-dialog live-dialog';
  dialog.setAttribute('aria-label','项目跟进规则');
  dialog.innerHTML='<h3>项目跟进规则</h3><form>'+
    '<label>适用范围<select name="scope"><option value="project">仅此项目</option><option value="all">全局默认</option></select></label>'+
    '<div class="wm-reply-options"><div class="wm-reply-help"></div></div>'+
    '<p role="alert"></p><div class="actions"><button type="button">取消</button>'+
    '<button type="submit" class="primary" disabled>保存规则</button></div></form>';
  doc.body.append(dialog);
  const form=dialog.querySelector('form'), scope=form.elements.scope, options=form.querySelector('.wm-reply-options');
  const alert=form.querySelector('[role=alert]'), save=form.querySelector('[type=submit]');
  const dates={agreed_start:'约定开始日',first_payment_date:'实际首款日', first_due_date:'首次应更新日'};
  const numbers={first_days:'首次更新宽限天数',late_days:'后续更新宽限天数',strong_cycles:'加强提醒所需断更周期',
    final_reminders:'最终通知前提醒次数',encourage_cycles:'鼓励所需连续更新周期',encourage_cooldown:'鼓励间隔周数'};
  const fields={};
  for(const [name,label] of Object.entries({...dates,...numbers})){
    const box=doc.createElement('label');
    const input=doc.createElement('input');
    box.textContent=label;
    input.name=name;input.type=name in dates?'date':'number';
    if(name in numbers){input.min=1;input.max=365;input.placeholder='留空以恢复默认'}
    fields[name]=input;
    box.append(input);options.append(box);
  }
  const cancel=dialog.querySelector('button[type=button]');
  cancel.dataset.discardEdit='';
  cancel.onclick=()=>dialog.close();
  dialog.onclose=()=>dialog.remove();
  dialog.oncancel=e=>{if(cancel.disabled)e.preventDefault()};
  let original={};
  async function loadSettings(){
    const project=scope.value==='project';
    options.hidden=save.disabled=scope.disabled=true;
    alert.textContent='读取中…';
    try{
      const {settings}=await api(endpoint+(project?'?topic_id='+encodeURIComponent(topic):''));
      original={};
      for(const [name,input] of Object.entries(fields)){
        input.parentElement.hidden=name in dates&&!project;
        input.value=settings[name]??'';
        original[name]=input.value;
      }
      form.querySelector('.wm-reply-help').textContent=project?
        '项目 #'+topic+' 优先使用约定开始日，未约定时按实际首款日计时。只保存修改项，清空可恢复默认。':
        '调整所有未单独设置的项目。规则仅用于提醒，不会自动关停项目。';
      alert.textContent='';options.hidden=save.disabled=false;SparkEdits.resetDialog(dialog);
    }catch(error){alert.textContent=error.message}
    finally{scope.disabled=false}
  }
  let selectedScope=scope.value;
  scope.onchange=()=>{
    if(Object.entries(fields).some(([name,field])=>field.value!==original[name])&&
       !doc.defaultView.confirm('切换适用范围会清空当前规则修改。继续吗？')){
      scope.value=selectedScope;return;
    }
    selectedScope=scope.value;loadSettings();
  };
  form.onsubmit=async e=>{
    e.preventDefault();
    if(save.disabled)return;
    const data={};
    for(const [name,input] of Object.entries(fields)){
      if(!input.parentElement.hidden&&input.value!==original[name])data[name]=input.value;
    }
    if(!Object.keys(data).length){dialog.close();return}
    if(scope.value==='project')data.topic_id=topic;
    cancel.disabled=save.disabled=scope.disabled=true;
    try{
      await api(endpoint,{method:'POST',body:JSON.stringify(data)});
      dialog.close();await refresh();
    }catch(error){alert.textContent=error.message}
    finally{cancel.disabled=save.disabled=scope.disabled=false}
  };
  dialog.showModal();
  await loadSettings();
}

// The extension and live meeting still depend on the in-memory dirty map.
// Persist only this tab's own edits, never a session token or other members' opinions.
const OpinionDrafts=(()=>{
  const prefix='spark.opinion.v1:';
  const local=new Map();
  // Local accounts can bind a non-committee Talk name without a drafting identity.
  const accountKey=session=>session?.draft_identity?.account??forumMember(session);
  function scope(member,topic,week){
    const session=state?.session;
    return prefix+JSON.stringify([session?.username,accountKey(session),member,String(topic),week])+':';
  }
  function key(member,topic,week,number,subject){
    return scope(member,topic,week)+JSON.stringify([number,subject]);
  }
  function get(id){
    if(local.has(id))return local.get(id);
    try{
      const draft=JSON.parse(sessionStorage.getItem(id));
      if(draft?.base&&typeof draft.note==='string'&&typeof draft.decision==='string')return draft;
    }catch{}
  }
  function set(id,draft){
    const changed=Boolean(draft)!==Boolean(get(id));
    try{
      if(draft)sessionStorage.setItem(id,JSON.stringify(draft));
      else sessionStorage.removeItem(id);
      local.delete(id);
      return true;
    }catch{
      local.set(id,draft);
      return false;
    }finally{
      if(changed)syncMarkers();
    }
  }
  function keys(){
    const ids=new Set(local.keys());
    try{for(const id of Object.keys(sessionStorage))if(id.startsWith(prefix))ids.add(id)}catch{}
    return ids;
  }
  // The tab may have been used by a different account earlier. Scope even
  // markers, exit warnings and logout cleanup to the signed-in member.
  function* entries(){
    const session=state?.session;
    if(!session)return;
    const member=session.committee_member===false?session.username:forumMember(session);
    for(const id of keys()){
      try{
        const cut=id.lastIndexOf(']:[')+1;
        const [user,account,who,topic,week]=JSON.parse(id.slice(prefix.length,cut));
        const [round,subject]=JSON.parse(id.slice(cut+1));
        if(user!==(session.username??null)||account!==accountKey(session)||
            member&&member!==who||typeof subject!=='string')continue;
        const draft=get(id);
        if(draft)yield {id,who,topic,week,round,subject,draft};
      }catch{}
    }
  }
  function inactive(member,topic,week,number,active){
    return [...entries()].filter(row=>row.who===member&&row.topic===String(topic)&&
      (row.week<week||row.week===week&&row.round<=number&&!active.has(row.id)));
  }
  function remove(id){
    set(id,null);
    for(const [key,edit] of meetingOpinionEdits){
      if(edit.draftId===id)meetingOpinionEdits.delete(key);
    }
  }
  function mark(parent,topic,week,round){
    const badge=parent.ownerDocument.createElement('span');
    badge.className='mi-draft-marker';
    badge.dataset.draftTopic=String(topic);badge.dataset.draftWeek=week;
    if(round)badge.dataset.draftRound=String(round);
    updateMarker(badge,[...entries(),...(window.SparkReferences?.entries()||[])]);
    parent.append(badge);
  }
  function updateMarker(badge,drafts){
    const {draftTopic,draftWeek,draftRound}=badge.dataset;
    const related=drafts.filter(row=>row.topic===draftTopic&&row.week<=draftWeek);
    const current=related.some(row=>row.week===draftWeek&&(!draftRound||row.round===Number(draftRound)));
    badge.textContent=current?'有草稿未提交':related.length?'有旧草稿':'';
    badge.hidden=!related.length;
  }
  function syncMarkers(){
    const drafts=[...entries(),...(window.SparkReferences?.entries()||[])];
    for(const badge of document.querySelectorAll('[data-draft-topic]')){
      updateMarker(badge,drafts);
    }
  }
  const stored=()=>![...local.values()].some(Boolean);
  return {key,get,set,remove,inactive,stored,mark,syncMarkers,any:()=>!entries().next().done,
    clear(){for(const {id} of entries())remove(id)}};
})();

function opinionComposer(root,editor,topic,week,number,target){
  const doc=root.ownerDocument;
  const heading=doc.createElement('div'),info=doc.createElement('div');
  heading.className='mi-editor-head';
  heading.innerHTML='<strong></strong><span></span>';
  heading.firstChild.textContent=target;
  heading.lastChild.textContent='项目 #'+topic+' · '+reviewWeekLabel(week)+' · 第 '+number+' 轮';
  info.className='mi-editor-meta';
  info.innerHTML='<span></span><span></span>';
  const field=editor.closest('label');
  field.before(heading);field.after(info);
  field.classList.add('mi-note-field');
  return (dirty,stored,canVote,readonly=false,mustVote=false)=>{
    info.firstChild.textContent=dirty?(stored?'仅在本标签页暂存，关页后丢失':'仅本页暂存，刷新前请复制'):
      readonly?'只读，不能提交':mustVote?'需重新表态，可附留言':canVote?'可只表态，也可只留言':'只留言，不计票';
    info.lastChild.textContent=editor.value.length+' / '+editor.maxLength;
    info.classList.toggle('mi-storage-warning',dirty&&!stored);
  };
}

function confirmOpinionWithdrawal(root,target,original,retain,withdraw){
  const doc=root.ownerDocument,dialog=doc.createElement('dialog');
  dialog.className='comment-dialog mi-withdraw-dialog';
  dialog.setAttribute('aria-label','确认是否撤票');
  dialog.innerHTML='<h3>要撤回原票吗？</h3><p></p><div class="actions">'+
    '<button type="button" class="primary" autofocus>保留原票，返回编辑</button>'+
    '<button type="button" class="mi-withdraw">撤票并留言</button></div>';
  dialog.querySelector('p').textContent=target+' 的原表态是「'+original+'」。撤票后只保留本次留言，不计票。';
  dialog.querySelector('.primary').onclick=()=>{dialog.close();retain()};
  dialog.querySelector('.mi-withdraw').onclick=()=>{dialog.close();withdraw()};
  dialog.onclose=()=>dialog.remove();
  root.append(dialog);
  dialog.showModal();
}

function paymentSuggestionLabel(row){
  return row?.suggested_amount?'建议 '+row.suggested_amount+' '+(row.suggested_currency||''):'';
}
function opinionSummary(row,empty){
  return [voteLabel(row,empty),paymentSuggestionLabel(row)].filter(Boolean).join(' · ');
}

// An empty note requires a ballot write. Never silently refresh the material basis.
function confirmEmptyNote(doc){
  return doc.defaultView.confirm('清空留言需要按当前材料重新提交表态。确认已核对材料并重新表态？');
}

function opinionReceipt(root,target,prior,own){
  if(!own)return;
  const receipt=root.ownerDocument.createElement('p');
  receipt.className='mi-opinion-receipt';
  receipt.setAttribute('role','status');
  const before=prior&&opinionSummary(prior,'仅留言'),after=opinionSummary(own,'仅留言，不计票');
  const changed=before&&before!==after&&(prior.decision||own.decision);
  receipt.textContent=target+' · '+(changed?before+' → ':before?'已更新 · ':'已提交 · ')+after+
    (own.needs_review?' · 待复核，暂不计票':'');
  root.querySelector('.mi-opinion-receipt')?.remove();
  root.append(receipt);
  receipt.scrollIntoView({block:'nearest'});
}

function showPreviousDrafts(root,value,topic,week,primaryId,reuse,restoreMatter){
  root.querySelector('.mi-previous-drafts')?.remove();
  const active=new Set();
  if(!value.closed){
    active.add(primaryId);
    for(const item of value.matters?.items||[]){
      if(!item.primary&&!item.read_only&&!value.period_closed)
        active.add(OpinionDrafts.key(value.username,topic,week,value.number,'matter:'+item.id));
    }
  }
  const drafts=OpinionDrafts.inactive(value.username,topic,week,value.number,active);
  if(!drafts.length)return;
  const doc=root.ownerDocument,box=doc.createElement('details');
  box.className='mi-previous-drafts';
  box.innerHTML='<summary>未沿用的草稿 · 未提交</summary>';
  for(const {id,round,week:from,subject,draft} of drafts){
    const row=doc.createElement('div'),remove=doc.createElement('button');
    row.className='pre-wrap';
    const budget=globalThis.PartialSettlement?.label({...draft,budget_basis:draft.basis})||draft.budget;
    row.textContent=[from===week?'':reviewWeekLabel(from),round?'第 '+round+' 轮':'',draft.target,draft.decision,budget,paymentSuggestionLabel(draft)].filter(Boolean).join(' · ')+'\n'+draft.note;
    let shortcut;
    function removeRow(){
      row.remove();shortcut?.remove();
      if(!box.querySelector('div'))box.remove();
    }
    remove.type='button';remove.textContent='丢弃草稿';
    remove.onclick=()=>{
      if(!doc.defaultView.confirm('丢弃这份未提交的草稿？'))return;
      OpinionDrafts.remove(id);
      SparkEdits.sync();globalThis.SparkMeeting?.busyChanged();
      removeRow();
    };
    const samePeriod=from===week&&round<value.number;
    const item=value.matters?.items?.find(item=>!item.primary&&!item.read_only&&subject==='matter:'+item.id);
    if(samePeriod&&subject.startsWith('primary:')&&draft.note&&reuse&&
        OpinionDrafts.key(value.username,topic,week,value.number,subject)===primaryId){
      const use=doc.createElement('button');
      use.type='button';use.textContent='沿用这段留言';
      use.onclick=()=>reuse(draft,round);
      row.append(' ',use);
    }else if(samePeriod&&restoreMatter&&item&&item.version&&item.version===draft.base.version){
      const use=doc.createElement('button');
      use.type='button';use.textContent='恢复本项草稿';
      use.onclick=()=>{if(restoreMatter(item,id,draft))removeRow()};
      row.append(' ',use);
      const line=[...root.querySelectorAll('.mi-matter')].find(el=>el.dataset.matter===item.id);
      if(line&&!OpinionDrafts.get(OpinionDrafts.key(value.username,topic,week,value.number,subject))){
        shortcut=doc.createElement('button');shortcut.type='button';
        shortcut.className='mi-recover-matter';
        shortcut.textContent='恢复本项草稿（第 '+round+' 轮）';
        shortcut.onclick=use.onclick;
        line.append(' ',shortcut);
      }
    }
    row.append(' ',remove);box.append(row);
  }
  root.querySelector('.mi-editor-head').before(box);
}

// Payment suggestions belong to a single independent matter. Keep decimal strings exact.
function paymentSuggestion(form,choice,item,choose,update,funds){
  const doc=form.ownerDocument,group=doc.createElement('div'),label=doc.createElement('label');
  group.className='mi-payment-advice';
  const input=doc.createElement('input');
  input.inputMode='decimal';input.maxLength=128;input.placeholder='未定可留空';
  label.append('建议金额（选填）',input);
  const currency=choose('币种',Object.keys(item.suggestion_scales).map(unit=>[unit,unit]));
  const hint=doc.createElement('small');
  hint.textContent='仅供讨论，留空不代表同意全额，不形成批准或付款。';
  const warning=doc.createElement('small');
  warning.className='mi-storage-warning';warning.setAttribute('role','status');
  group.append(label,currency.parentElement,hint,warning);
  form.append(group);
  input.oninput=currency.onchange=update;
  return {
    restore(value){
      input.value=value?.suggested_amount||'';
      currency.value=value?.suggested_currency||'';
    },
    read(){
      group.hidden=choice.value!=='同意拨款';
      const amount=group.hidden?'':input.value.trim();
      currency.required=Boolean(amount);
      warning.textContent=globalThis.PartialSettlement?.paymentHint?.(funds,amount,currency.value).warning||'';
      warning.hidden=!warning.textContent;
      return {suggested_amount:amount,suggested_currency:amount?currency.value:''};
    },
    disable(blocked){input.disabled=currency.disabled=blocked}
  };
}

// Read-only context from the same execution facts as the review card.
function showFunds(form,item,info,topic){
  const doc=form.ownerDocument,box=doc.createElement('dl');box.className='mi-funds';
  const request=info?.requests?.find(row=>String(row.floor)===String(item.floor));
  const {formatAmount,paymentHint}=globalThis.PartialSettlement||{};
  if(!formatAmount||!paymentHint){
    box.textContent='资金数据暂不可用，请先核对请款原文。';
    if(item.floor)box.append(' ',miFloorLink(topic,item.floor,'#'+item.floor));
    form.append(box);
    return;
  }
  const rows=[['本次申请',request?.summary],
    ['立项',formatAmount(info?.grant_usd,'USD')+' / '+formatAmount(info?.grant_ckb,'CKB')],
    ['已付',formatAmount(info?.paid_ckb,'CKB')],['已批未付',formatAmount(info?.reserved_ckb,'CKB')],
    ['可用余额',paymentHint(info).balance]];
  for(const [name,text] of rows){
    const term=doc.createElement('dt'),detail=doc.createElement('dd');
    term.textContent=name;detail.textContent=text||'请核对原文';
    if(name==='本次申请'&&item.floor)detail.append(' ',miFloorLink(topic,item.floor,'#'+item.floor));
    box.append(term,detail);
  }
  form.append(box);
}
// fetch() rejects with a TypeError when no response arrived. The write may still have succeeded.
function submitError(error,dialog){
  const next=dialog?'暂存并关闭窗口，再点「刷新意见」':'点「刷新意见」';
  if(error instanceof TypeError)return '网络中断，尚不确定是否已提交。请先'+next+'核对，再决定是否重新提交。';
  if(error.status===409&&!error.sessionChanged)return error.message+' 请'+next+'核对。';
  return error.message;
}
// Other matters have independent revisions. Never replay a draft vote on a new revision.
function matterEditor(form,choice,item,own,id,target,topic,week,number,choose,funds,hasPendingReferences){
  const doc=form.ownerDocument,field=doc.createElement('label'),note=doc.createElement('textarea');
  const decision=choice&&!own?.needs_review&&!own?.origin_week?own?.decision||'':'';
  const advice=choice&&item.kind==='payment'&&item.suggestion_scales?
    paymentSuggestion(form,choice,item,choose,update,funds):null;
  const original=decision==='同意拨款'?own:null;
  const amountOf=value=>globalThis.PartialSettlement?.normalizeAmount?.(value?.suggested_amount,value?.suggested_currency)
    ??value?.suggested_amount??'';
  const sameChoice=value=>value.decision===decision&&amountOf(value)===amountOf(original)&&
    (value.suggested_currency||'')===(original?.suggested_currency||'');
  let draft=OpinionDrafts.get(id);
  if(draft&&own&&!own.needs_review&&draft.note.trim()===(own.note||'').trim()&&sameChoice(draft)){
    OpinionDrafts.set(id,null);draft=null;
  }
  let stale=Boolean(draft&&(draft.base.version!==item.version||
    draft.decision&&(!choice||!item.choices.includes(draft.decision))||
    draft.suggested_amount&&!advice));
  if(choice)choice.value=stale?'':draft?.decision??decision;
  advice?.restore(stale?null:draft||original);
  note.maxLength=4000;note.value=draft?.note??own?.note??'';
  field.append('本项留言',note);form.prepend(field);
  const compose=opinionComposer(form,note,topic,week,number,target);
  if(own){
    const current=doc.createElement('p');
    current.className='mi-current-vote pre-wrap';
    current.textContent=(own.needs_review?'待复核，不计票 · ':'已提交 · ')+opinionSummary(own,'仅留言')+
      (stale&&own.note?'\n'+own.note:'');
    field.before(current);
    if(own.needs_review)current.append('。仅补留言不会重新计票，请核对材料后再表态。');
  }
  const warning=doc.createElement('div');
  warning.className='mi-opinion-conflict';
  warning.hidden=!stale;
  warning.innerHTML='<p></p><button type="button">已核对，继续编辑</button>';
  warning.firstChild.textContent='本项版本已变化。草稿'+(draft?.decision?'原选「'+opinionSummary(draft)+'」，':'')+
    '只恢复留言，请核对当前记录后再修改表态或金额。';
  form.append(warning);
  const read=()=>({decision:choice?.value||'',note:note.value,...advice?.read()});
  function payload(hasReferences){
    const current=read();
    const request={action:'vote',id:item.id,version:item.version,note:current.note};
    // Omission is a note patch. An explicit empty decision or amount revokes it.
    if(sameChoice(current)){
      if(hasReferences&&!current.note.trim()&&own?.decision&&!own.note){
        form.querySelector('[role=alert]').textContent='请写一句留言再更新引用，原表态和建议金额会保留。';return;
      }
      if(!hasReferences&&own&&current.note.trim()===(own.note||'').trim()){
        form.querySelector('[role=alert]').textContent='已保存，没有新的修改';return;
      }
      if(current.note.trim())return request;
      if(own?.note&&!confirmEmptyNote(doc))return;
    }
    request.decision=current.decision;
    if(advice&&(current.suggested_amount||own?.suggested_amount)){
      request.suggested_amount=current.suggested_amount;
      request.suggested_currency=current.suggested_amount?current.suggested_currency:'';
    }
    return request;
  }
  function update(){
    const current=read();
    if(stale)draft={...draft,note:current.note};
    else draft=current.note!==(own?.note||'')||!sameChoice(current)?
      {...current,base:{version:item.version},target}:null;
    compose(Boolean(draft),OpinionDrafts.set(id,draft),Boolean(choice));
    const drop=form.querySelector('.live-cancel');
    const unsaved=draft||hasPendingReferences();
    if(drop)drop.hidden=!unsaved;
    const leave=form.querySelector('.mi-keep-close');
    if(leave)leave.textContent=unsaved?'暂存并关闭':'关闭';
  }
  function retain(){
    if(choice)choice.value=decision;
    advice?.restore(original);
    update();note.focus();
  }
  note.oninput=update;
  if(choice)choice.onchange=update;
  warning.lastChild.onclick=()=>{
    warning.remove();stale=false;
    if(choice)choice.disabled=false;
    advice?.disable(false);
    form.querySelector('[type=submit]').disabled=false;
    retain();
  };
  return {
    payload,decision,retain,original:own&&opinionSummary(own),
    discard(){OpinionDrafts.set(id,null)},
    init(dialog){
      if(choice)choice.disabled=stale;
      advice?.disable(stale);
      form.querySelector('[type=submit]').disabled=stale;
      if(dialog.matches('dialog')){
        const close=doc.createElement('button');
        close.type='button';close.textContent='暂存并关闭';
        close.onclick=()=>dialog.close();
        close.className='mi-keep-close';dialog.dataset.autosave='1';
        form.querySelector('.actions .primary').before(close);
        if(draft)SparkEdits.stage(dialog);
      }
      update();
    }
  };
}

// pending_reviewers also includes independent matters, such as a payment on the same floor.
function pendingPrimaryReview(value){
  if(value.closed||value.period_closed)return;
  for(const round of value.period_reviews||[]){
    const item=round.items.find(row=>row.username===value.username&&row.needs_review&&row.decision);
    if(item)return {number:round.number,item};
  }
}
function renderMeetingOpinions(pane,topicId,week){
  let key,draftId,subject,target,compose,prior,reusedRound,stored=true,unknown=false;
  const session={...state?.session};
  function stageLocal(edit){
    if(edit)meetingOpinionEdits.set(key,{...edit,draftId,target,reusedRound});
    else{meetingOpinionEdits.delete(key);reusedRound=undefined}
    stored=OpinionDrafts.set(draftId,meetingOpinionEdits.get(key));
  }
  function committed(edit,record){
    // A copied note never transfers the source ballot or budget. Only retire
    // a previous text-only draft when the server confirms that exact text.
    const round=edit?.reusedRound;
    if(Number.isInteger(round)&&round<context.number&&record?.note?.trim()===edit.note.trim()){
      const id=OpinionDrafts.key(context.username,topicId,week,round,subject);
      const source=OpinionDrafts.get(id);
      if(source&&!source.decision&&!source.budget&&source.note.trim()===edit.note.trim())OpinionDrafts.remove(id);
    }
    stageLocal(null);
  }
  const jump=document.createElement('div');
  jump.className='mi-opinion-jump';
  jump.hidden=true;
  jump.innerHTML='<button type="button">写意见</button><button type="button" hidden></button>';
  pane.prepend(jump);
  function goTo(field,anchor){
    jump.classList.add('mi-writing');
    const header=pane.parentElement.querySelector('.mi-detail-head');
    anchor.style.scrollMarginTop=((header?.offsetHeight||0)+10)+'px';
    field.focus({preventScroll:true});
    anchor.scrollIntoView({block:'start'});
    pane.parentElement.scrollIntoView({block:'nearest'});
  }
  jump.firstChild.onclick=()=>goTo(editor,section.querySelector('.mi-editor-head'));
  jump.lastChild.onclick=()=>{
    const box=section.querySelector('.mi-matters');
    if(box){box.open=true;goTo(box.querySelector('summary'),box)}
  };
  const agreementSlot=pane.querySelector('.mi-agreement-slot');
  const section=document.createElement('section');
  section.className='mi-opinions';
  section.innerHTML='<div class="panel-head"><h3>委员会会前意见</h3><button type="button" class="mi-reload-opinions">刷新意见</button></div>'+
    '<p class="muted mi-opinion-week"></p>'+
    '<label>我的具体意见<textarea rows="3" maxlength="4000" class="mi-own-opinion"></textarea></label>'+
    '<p class="mi-current-vote" hidden></p>'+
    '<p class="mi-preview-hint" hidden>联络员本地预览，不计票、不保存。只有「提交留言」会发送具体意见。</p>'+
    '<div class="mi-opinion-buttons" role="group" aria-label="本项表态，再点已选项可取消选择"></div>'+
    '<div class="mi-choice" hidden><label class="inline-check"><input type="checkbox" class="check mi-lean"><span></span></label><strong aria-live="polite"></strong></div>'+
    '<label hidden>本次建议拨款（选填，USD 或立项总额占比）<input class="mi-vote-budget" placeholder="例如 40% 或 400 USD" autocomplete="off"></label>'+
    '<p class="mi-amount-hint" aria-live="polite" hidden></p>'+
    '<div class="actions mi-preview-actions" hidden><button type="button" class="mi-preview-submit">提交评审</button><span class="muted mi-preview-status" role="status"></span></div>'+
    '<div class="actions"><button type="button" class="primary mi-save-opinion">提交评审</button>'+
    '<span class="muted mi-opinion-status" role="status"></span>'+
    '<button type="button" class="mi-discard-opinion" hidden>丢弃草稿</button></div>'+
    '<div class="mi-opinion-conflict" hidden><p class="pre-wrap" role="alert"></p>'+
    '<div class="actions"><button type="button" class="mi-keep-opinion mi-keep-local">已核对，保留我的修改</button>'+
    '<button type="button" class="mi-restore-opinion mi-use-latest">载入已保存意见</button></div></div>'+
    '<p class="mi-opinion-notice wm-hint" role="status" hidden></p>'+
    '<p class="mi-refs-left wm-hint" role="status" hidden></p>'+
    '<p class="mi-tally muted" hidden></p>'+
    '<ul class="mi-opinion-list" aria-label="委员意见"></ul>';
  pane.append(section);
  const editor=section.querySelector('.mi-own-opinion'),reload=section.querySelector('.mi-reload-opinions');
  let openMatter;
  const reader=globalThis.SparkReader?.bind(pane,section,topicId,week,(item,host)=>openMatter?.(item,host),controls);
  const save=section.querySelector('.mi-save-opinion'),status=section.querySelector('.mi-opinion-status');
  const discard=section.querySelector('.mi-discard-opinion');
  const restore=section.querySelector('.mi-restore-opinion'),keep=section.querySelector('.mi-keep-opinion');
  const notice=section.querySelector('.mi-opinion-notice'),comparison=section.querySelector('.mi-opinion-conflict');
  const buttons=section.querySelector('.mi-opinion-buttons'),list=section.querySelector('.mi-opinion-list');
  section.querySelector('.mi-opinion-week').textContent=reviewWeekLabel(week)+' · 供委员参考';
  const choice=section.querySelector('.mi-choice'),lean=section.querySelector('.mi-lean');
  const amount=section.querySelector('.mi-vote-budget');
  const previewHint=section.querySelector('.mi-preview-hint'),previewActions=section.querySelector('.mi-preview-actions');
  const previewSubmit=section.querySelector('.mi-preview-submit'),previewStatus=section.querySelector('.mi-preview-status');
  let preview=false,requiresVote=false;
  const canChoose=()=>canVote||preview;
  const canPropose=()=>canChoose()&&context.execution?.scene&&['通过评审','部分通过并结项','关停并部分拨款'].includes(ownDecision);
  const proposed=()=>canPropose()?amount.value.trim():'';
  const amountHint=section.querySelector('.mi-amount-hint');
  const suggestion=()=>canPropose()&&ownDecision!=='部分通过并结项'?
    globalThis.PartialSettlement?.proposalHint?.(context.execution,proposed(),ownDecision):null;
  const partial=globalThis.PartialSettlement?.editor(amount,()=>context.execution,{vote:true,changed:stageBallot});
  const setBasis=basis=>partial?.reset(canPropose()&&ownDecision==='部分通过并结项',basis||'total');
  const tally=section.querySelector('.mi-tally');
  let ownDecision='',canVote=false,busy=false,loaded=false,context={},rules={};
  let saved={},editBase=saved,conflict='';
  const moved=()=>editBase.routineFloor!==saved.routineFloor;
  const stale=()=>moved()||editBase.material!==saved.material||Boolean(editBase.requiresVote)!==Boolean(saved.requiresVote);
  const sameVote=(a,b)=>a.decision===b.decision&&a.budget===b.budget&&a.basis===b.basis;
  const matchesSaved=edit=>edit.note.trim()===saved.note.trim()&&sameVote(edit,saved);
  let checkPending=false;
  const needsMaterials=value=>value.suspended||value.materials?.pending===true||checkPending;
  // The server keeps the effective vote, inherited or not, on a note-only update.
  const sameBallot=()=>!requiresVote&&(!canVote||sameVote(saved,{
    decision:ownDecision,budget:proposed(),basis:proposed()?partial?.basis()||'':''
  }));
  function showDiscard(){
    discard.hidden=(!meetingOpinionEdits.has(key)&&!reader?.drafted('primary'))||stale()||Boolean(conflict);
  }
  function setStatus(message='',nearActions=false){
    // The sidebar checks this exact text before navigating away, even during a request.
    SparkEdits.sync();
    const dirty=meetingOpinionEdits.has(key);
    compose?.(dirty,stored,canVote,context.closed||context.period_closed||unknown,requiresVote);
    showDiscard();
    status.textContent=dirty?'尚未提交':message;
    if(miDetailWindow)syncDetachedOpinionStatus();
    notice.textContent=(dirty&&message)||conflict;
    reader?.status(message||conflict,nearActions);
    notice.hidden=!notice.textContent;
  }
  discard.onclick=restore.onclick=()=>{
    const refs=reader?.drafted('primary');
    if(busy||!loaded||conflict||(!meetingOpinionEdits.has(key)&&!refs)||
        !section.ownerDocument.defaultView.confirm(refs?'丢弃本事项未提交的意见和引用，载入已保存的记录？':
          '放弃本页未提交的修改，载入已保存的意见和表态？'))return;
    stageLocal(null);
    reader?.discardReferences('primary');
    show(context);
    setStatus('已载入本轮记录');
    controls();
    globalThis.SparkMeeting?.busyChanged();
  };
  keep.onclick=()=>{
    const edit=meetingOpinionEdits.get(key);
    if(busy||!loaded||conflict||!stale()||!edit||editBase.scene!==saved.scene)return;
    // Reapply only local changes. A vote, its amount and its basis belong together.
    const vote=requiresVote||sameVote(edit,editBase)?saved:edit;
    const note=edit.note.trim()===editBase.note.trim()?saved.note:edit.note;
    const changedBoth=[];
    if(!sameVote(vote,saved)&&!sameVote(saved,editBase))changedBoth.push('表态或建议金额');
    if(note.trim()!==saved.note.trim()&&saved.note!==editBase.note)changedBoth.push('留言');
    if(changedBoth.length&&!section.ownerDocument.defaultView.confirm(
      '其他页面也修改了'+changedBoth.join('和')+'。保留本页版本？再次提交后才会替换已保存的记录。'))return;
    stageLocal({decision:vote.decision,budget:vote.budget,basis:vote.basis,note,base:saved});
    show(context);
    editor.focus();
    setStatus(meetingOpinionEdits.has(key)?'已保留本页修改。请核对表态和留言后再提交。':'与已保存的意见一致');
    controls();
    globalThis.SparkMeeting?.busyChanged();
  };
  let sceneControls;
  save.disabled=true;editor.disabled=true;
  const restart=document.createElement('button');restart.type='button';restart.textContent='开启新一轮评审';
  restart.hidden=true;restart.className='mi-restart';section.append(restart);
  restart.onclick=async()=>{
    const cast=Object.values(context.votes||{}).reduce((sum,count)=>sum+count,0);
    const warning=(cast?'本轮主事项的 '+cast+' 票将停止计票，委员需要重新表态。':'')+
      (meetingOpinionEdits.has(key)?'本轮草稿只在本标签页保留供复制。':'');
    if(busy||!loaded||conflict||stale()||!section.ownerDocument.defaultView.confirm('开始新的项目评审？'+warning+'本轮主事项意见将归档。独立事项按各自版本计票。已生成的回复草稿保留。'))return;
    busy=true;controls();
    try{
      const revision=agreementSlot?.dataset.revision;
      const result=await api('/api/meeting-items/restart',{method:'POST',body:JSON.stringify({topic_id:topicId,week,token:context.token})});
      meetingOpinionEdits.delete(key);show(result,revision);setStatus('已开启新一轮');
      await refreshRecords('meeting-items');
      const active=miDetailsByTopic.get(topicId);
      if(active&&section.isConnected)showMiDetail(active.item,active.label,active.weekly);
    }catch(e){setStatus(e.message)}
    finally{busy=false;controls()}
  };
  // Staged changes stay local to this member and round until one explicit submission.
  function stage(){
    if(!loaded||busy||context.closed)return;
    const decision=canVote?ownDecision:'',budget=canVote?proposed():'';
    const edit={decision,note:editor.value,budget,basis:budget?partial?.basis()||'':'',base:editBase};
    save.parentElement.querySelector('.mi-opinion-receipt')?.remove();
    if(!stale()&&matchesSaved(edit)){stageLocal(null);editBase=saved}
    else stageLocal(edit);
    setStatus();
    globalThis.SparkMeeting?.busyChanged();
    controls();
  }
  // Previewing a ballot never stages an edit or changes the live meeting's busy state.
  function stageBallot(){
    if(!preview)return stage();
    previewStatus.textContent='';
    controls();
  }
  function primary(){
    return rules.primary?.find(label=>ownDecision===label||rules.options?.[label]?.choice===ownDecision)||'';
  }
  function renderBallot(){
    buttons.replaceChildren();
    if(!canChoose())return;
    // Amounts belong to one choice in this ballot, not the next choice.
    const amounts=new Map();
    for(const label of rules.primary){
      const button=document.createElement('button');button.type='button';button.textContent=label;
      button.onclick=event=>{
        if(busy||!loaded||context.closed||event.detail>1)return;
        if(canPropose())amounts.set(ownDecision,{budget:amount.value,basis:partial?.basis()});
        ownDecision=label===primary()?'':label;
        const proposal=amounts.get(ownDecision)||(canVote&&ownDecision===saved.decision?saved:null);
        amount.value=proposal?.budget||'';
        setBasis(proposal?.basis);
        stageBallot();
      };
      buttons.append(button);
    }
  }
  lean.onchange=()=>{
    const base=primary();
    if(!base||!rules.options[base]||busy||!loaded||context.closed)return;
    ownDecision=lean.checked?rules.options[base].choice:base;stageBallot();
  };
  function controls(){
    reader?.lock(busy,loaded);
    reload.disabled=busy;editor.disabled=busy||!loaded||context.closed;
    editor.readOnly=Boolean(context.period_closed||unknown);
    sceneControls?.(editor.disabled);
    const blocked=Boolean(conflict)||stale()||needsMaterials(context)||editor.readOnly;
    restart.disabled=busy||!loaded||blocked;
    comparison.hidden=!stale()||Boolean(conflict);
    keep.hidden=editBase.scene!==saved.scene;
    keep.disabled=restore.disabled=discard.disabled=busy||!loaded;
    const estimate=suggestion();
    save.disabled=editor.disabled||blocked||requiresVote&&!ownDecision||Boolean(!preview&&estimate?.error&&!sameBallot())||(!(canVote&&ownDecision)&&!editor.value.trim());
    save.textContent=!canVote?'提交留言':!ownDecision&&editor.value.trim()?'仅提交留言':'提交评审';
    save.classList.toggle('mi-submit-note',preview);
    previewHint.hidden=previewActions.hidden=!preview;
    previewSubmit.disabled=editor.disabled||!preview||!ownDecision||Boolean(estimate?.error);
    buttons.style.display=canChoose()?'':'none';
    const base=primary(),option=rules.options?.[base];
    for(const button of buttons.children){
      button.disabled=editor.disabled;
      button.setAttribute('aria-pressed',String(base===button.textContent));
    }
    choice.hidden=!canChoose()||!ownDecision;
    amount.parentElement.hidden=!canPropose();
    amount.disabled=editor.disabled||!canPropose();
    amountHint.hidden=!estimate;
    amountHint.textContent=[estimate?.text,estimate?.error].filter(Boolean).join('。');
    amountHint.classList.toggle('mi-storage-warning',Boolean(estimate?.error));
    amount.setAttribute('aria-invalid',String(Boolean(estimate?.error)));
    partial?.refresh();
    lean.parentElement.hidden=!option;lean.disabled=editor.disabled||!option;
    lean.checked=Boolean(option&&ownDecision===option.choice);
    lean.nextElementSibling.textContent=option?.label||'';
    choice.querySelector('strong').textContent=ownDecision?
      (base?'':'沿用旧表态 · '+ownDecision+'　')+(preview?'模拟表态 · ':'本票计为')+(rules.counted_as?.[ownDecision]||ownDecision):'';
    if(requiresVote&&!ownDecision)save.textContent='请重新表态';
    if(saved.decision&&canVote){
      if(!ownDecision)save.textContent='核对原票';
      else if(sameBallot()&&prior?.origin_week&&editor.value.trim()===saved.note.trim())save.textContent='本周继续「'+voteLabel(prior)+'」';
      else if(sameBallot())save.textContent=editor.value.trim()?'保留原票，更新留言':
        saved.note?'核对并清空留言':'已表态';
    }
    const left=section.querySelector('.mi-refs-left');
    left.textContent=reader?.referencesLeft('primary')||'';left.hidden=!left.textContent;
    showDiscard();
    if(reader?.pending('primary')&&prior&&sameBallot()&&editor.value.trim()===saved.note.trim()){
      save.textContent=editor.value.trim()?'更新引用':'写一句留言后更新引用';
    }else if(reader?.pending('primary')&&!prior&&!ownDecision&&!editor.value.trim()){
      save.textContent='请表态或写一句留言';
    }else if(prior&&!prior.origin_week&&!prior.needs_review&&!blocked&&sameBallot()&&editor.value.trim()===saved.note.trim()){
      save.disabled=true;
      save.textContent='已提交，无新修改';
    }
  }
  function renderSceneEditor(card,value){
    const edit=value.scene_edit,info=value.execution;
    if(!edit||value.closed||value.archived||pane.dataset.quick==='false'||globalThis.SparkMeeting?.locked())return;
    const doc=section.ownerDocument;
    const hint=doc.createElement('div');
    hint.className='mi-scene-hint wm-hint';
    hint.setAttribute('role','status');
    card.firstElementChild.after(hint);
    if(edit.blocked){hint.textContent=edit.blocked;return}
    if(!edit.token)return;
    const names=MinutesTable.sceneNames;
    card.querySelector('.wm-line > strong').textContent=info.legacy?'本轮沿用旧版表决':'本次评审事项';
    const row=doc.createElement('div');
    row.className='mi-scene-edit';
    row.innerHTML='<select aria-label="调整评审事项"></select><button type="button" disabled>切换事项</button>';
    const select=row.querySelector('select'),change=row.querySelector('button');
    for(const [key,label] of Object.entries(names)){
      const option=doc.createElement('option');
      option.value=key;option.textContent=label;select.append(option);
    }
    select.value=info.scene;
    hint.before(row);
    const changed=()=>Object.hasOwn(names,select.value)&&(info.legacy||select.value!==info.scene);
    sceneControls=disabled=>{
      select.disabled=disabled;
      change.disabled=disabled||!changed();
    };
    select.onchange=()=>{
      hint.textContent=changed()?'当前仍按「'+(info.legacy?'旧版表决':names[info.scene])+'」评审。确认后所有委员同步切换。':'';
      controls();
    };
    change.onclick=async()=>{
      if(busy||!loaded||context!==value||!section.isConnected||!changed())return;
      if(globalThis.SparkMeeting?.locked()){hint.textContent='请在会议中调整评审事项。';return}
      if(globalThis.SparkVoice?.busy()||section.querySelector('.spark-voice[data-state="on"], .sv-polish:disabled, .sv-result:not([hidden])')){
        hint.textContent='请先结束语音输入，等待转写完成并核对整理结果。';return;
      }
      if(meetingOpinionEdits.has(key)||editor.value!==saved.note){
        hint.textContent='本轮有未提交的修改，请先提交或还原后再切换。';return;
      }
      const scene=select.value;
      const message=reviewWeekLabel(week)+' · 项目 #'+topicId+'\n切换为「'+names[scene]+'」并开启第 '+(value.number+1)+' 轮？'+
        '\n所有委员将同步切换。'+(edit.has_opinions?'原意见归档后仍在本期显示，原票待本人复核，不自动计入新事项。':'')+
        (preview&&ownDecision?'本地模拟选择和金额将清空。':'');
      if(!section.ownerDocument.defaultView.confirm(message)){select.value=info.scene;select.onchange();return}
      busy=true;controls();hint.textContent='正在切换…';
      const revision=agreementSlot?.dataset.revision;
      try{
        const result=await api('/api/meeting-items/scene',{method:'POST',body:JSON.stringify({
          topic_id:topicId,week,number:value.number,token:edit.token,review_scene:scene
        })});
        if(result.username!==value.username||result.number!==value.number+1||result.execution?.scene!==scene){
          loaded=false;hint.textContent='身份或评审事项已变化，请刷新意见后核对。';return;
        }
        if(section.isConnected&&!globalThis.SparkMeeting?.locked()){
          show(result,revision);
          setStatus('已切换至「'+names[scene]+'」');
        }
        refreshRecords('meeting-items').then(()=>{
          if(section.isConnected&&context===result)showHistory(result);
        });
      }catch(error){
        if([403,409].includes(error.status))loaded=false;
        hint.textContent=error.message+(loaded?'':' 请刷新意见后重试。');
      }finally{busy=false;controls()}
    };
  }
  function showPeriod(value,weekLine){
    section.querySelector('.mi-period')?.remove();
    const doc=section.ownerDocument,box=doc.createElement('div'),m=value.materials;
    box.className='mi-period';
    if(m){
      const line=doc.createElement('p');line.className=m.pending?'wm-hint':'muted';
      if(m.latest_floor)line.append('申请人最新 ',miFloorLink(topicId,m.latest_floor,'#'+m.latest_floor),' · ');
      line.append('评审依据 '+(m.basis_floor?'#'+m.basis_floor:'待核实'));
      if(m.observed_at)line.append(' · 采集于 '+fmtDate(m.observed_at));
      if(m.reason)line.append(' · '+m.reason);
      const checked=value.topic_check;
      if(m.pending||m.awaiting_sync||checked&&checked.outcome!=='updated')box.classList.add('mi-check-needed');
      const legacy=!Object.hasOwn(value,'can_check_topic')&&value.can_refresh_topic;
      if((value.can_check_topic||legacy)&&!value.closed&&!value.archived&&!value.period_closed&&
         pane.dataset.quick!=='false'&&!globalThis.SparkMeeting?.locked()){
        const current=()=>loaded&&context===value&&section.isConnected&&pane.dataset.topic===String(topicId)&&
          sameSessionIdentity(session,state.session)&&!globalThis.SparkMeeting?.locked();
        // Pending materials block submission. A draft that is already safe in
        // this tab must not also block the check that unlocks the editor.
        const keepDraft=()=>legacy||needsMaterials(value)||Boolean(conflict);
        const editing=()=>!OpinionDrafts.stored()||globalThis.SparkVoice?.busy()||
          (meetingOpinionEdits.has(key)?!keepDraft()||!stored:editor.value!==saved.note)||
          section.querySelector('.sv-polish:disabled,.sv-result:not([hidden])')||
          section.ownerDocument.querySelector('.mi-matter-dialog[open]');
        const action=(label,adopt)=>{
          const button=doc.createElement('button');
          button.type='button';button.textContent=label;
          button.onclick=async()=>{
            if(busy)return;
            if(!current())return setStatus('项目或身份已变化，请重新打开项目。');
            if(editing())return setStatus('有未提交内容，请先保留输入并核对意见。',true);
            if(adopt&&!section.ownerDocument.defaultView.confirm(reviewWeekLabel(week)+' · 项目 #'+topicId+
                '，确认采用本项目材料？依据变化可能影响其他委员计票，原意见保留，相关表态需本人复核。'+
                (meetingOpinionEdits.has(key)?'草稿保留在本标签页，更新后请核对材料和表态。':'')))return;
            if(!current()||editing())return;
            const revision=agreementSlot?.dataset.revision;
            busy=true;button.disabled=true;controls();setStatus('正在核对 Talk 原帖…');
            try{
              const request={topic_id:topicId,week};
              if(adopt&&!legacy)request.version=checked.version;
              const result=await api('/api/meeting-items/'+(adopt?'refresh-topic':'check-topic'),{
                method:'POST',body:JSON.stringify(request)});
              if(!current()||editing()||result.username!==value.username||
                 result.topic_id&&String(result.topic_id)!==String(topicId)||result.week&&result.week!==week){
                setStatus('请回原项目刷新核对，未替换当前页面。');return;
              }
              show(result,revision);
              setStatus(result.topic_check?'':'已核对本项目材料');
              if(result.topic_check?.outcome!=='review')await refreshRecords('meeting-items');
            }catch(error){
              if(adopt&&!legacy&&[403,409].includes(error.status))button.remove();
              setStatus(error.message);
            }finally{busy=false;button.disabled=false;controls()}
          };
          line.append(' ',button);
        };
        if(legacy)action('更新本项目材料',true);
        else action('检查本项目更新',false);
        if(checked){
          line.append(' · ');
          appendMaterialCheck(line,topicId,checked);
          if(!legacy&&checked.outcome==='review'&&value.can_refresh_topic&&checked.version)
            action('采用本项目材料',true);
        }
      }
      box.append(line);
    }
    if(value.execution?.reminder_conflict){
      const hint=doc.createElement('p');hint.className='wm-hint';
      hint.textContent=value.execution.reminder_conflict;
      box.append(hint);
    }
    if(value.period_closed||value.suspended){
      const hint=doc.createElement('p');hint.className='wm-hint';
      hint.textContent=value.period_closed?'本期评审已结束，仅供查阅。未完成事项请到新一期核对。':
        '材料尚未纳入主评审，原表态暂停计票。请核对申请人楼层和下方的独立事项。';
      box.append(hint);
    }
    if(value.period_reviews?.length||value.pending_reviewers?.length||value.period_reviewers&&value.matters){
      const title=doc.createElement('strong');
      title.textContent='本期已有 '+value.period_reviewers+' 人发表意见 · '+(value.pending_reviewers?.length||0)+' 人待复核';
      if(!value.period_closed&&value.pending_reviewers?.includes(value.username))title.append(' · 包含你的意见');
      box.append(title);
      for(const round of value.period_reviews||[]){
        for(const item of round.items){
          const p=doc.createElement('p');p.className='pre-wrap';
          p.append(item.username+' · '+fmtDate(item.updated_at)+' · 第 '+round.number+' 轮 · '+voteLabel(item,'仅留言'));
          const floor=item.basis?.request_floor||item.basis?.floor;
          if(floor)p.append(' · ',miFloorLink(topicId,floor,'原依据 #'+floor));
          else p.append(' · 原依据待核实');
          p.append('\n'+round.reason+(item.needs_review?' · 待本人复核':' · 历史意见')+'，不计入当前票数');
          if(item.note)p.append('\n'+item.note);
          if(item.needs_review&&item.username===value.username&&item.note&&!value.closed&&!value.period_closed){
            const copy=doc.createElement('button');copy.type='button';copy.textContent='沿用留言，重新表态';
            copy.onclick=()=>{
              if(busy||editor.disabled||context!==value||editor.value||meetingOpinionEdits.has(key)){
                setStatus('请先核对当前编辑内容。');return;
              }
              editor.value=item.note;stage();goTo(editor,section.querySelector('.mi-editor-head'));
            };
            p.append(' ',copy);
          }
          box.append(p);
        }
      }
    }
    if(box.childElementCount)weekLine.after(box);
  }
  // Keep the primary ballot and all its vote/amount rules intact. Every
  // additional matter is submitted separately against its own revision.
  const supportsMatter=item=>['progress','milestone','final','payment','extension','scope','question'].includes(item.kind);
  function showMatters(value,anchor){
    openMatter=null;
    const old=section.querySelector('.mi-matters'),expanded=old?.open;
    old?.remove();
    const data=value.matters;
    if(!data?.items)return;
    const session={...state?.session};
    const others=data.items.filter(item=>!item.primary);
    const primary=data.items.find(item=>item.primary);
    const writable=!value.closed&&!value.period_closed&&!value.archived&&pane.dataset.quick!=='false'&&!globalThis.SparkMeeting?.locked();
    const primaryInfo=primary?.merged_reviews?.length||primary?.history?.length||primary?.hint;
    const corrections=writable?(data.question_corrections||[]):[];
    if(!others.length&&!primaryInfo&&!corrections.length&&
        !(writable&&(data.can_propose||data.can_discover)))return;
    const doc=section.ownerDocument,box=doc.createElement('details'),heading=doc.createElement('summary');
    box.className='mi-matters';
    const disputed=data.items.some(item=>item.disputed);
    const mine=data.items.some(item=>(item.primary?item.merged_reviews:item.items)?.some(
      r=>r.username===value.username&&r.decision&&r.needs_review));
    heading.textContent=(others.length?'其他评审事项 · '+others.length+' 项':'关联意见与补充事项')+
      (mine&&writable?' · 有意见待你复核':'')+(disputed?' · 事项有分歧':'')+
      (data.can_propose&&writable?' · 可补充事项':'');
    box.open=mine||(expanded??Boolean(others.length||primaryInfo));
    box.append(heading);
    anchor.after(box);
    const label=item=>item.label+(item.floor?' · #'+item.floor:'');
    const draftKey=item=>OpinionDrafts.key(value.username,topicId,week,value.number,'matter:'+item.id);
    const ownReview=item=>item?.items?.find(r=>r.username===value.username&&!r.original_kind);
    function markDraft(item,row){
      row.querySelector('.mi-draft-marker')?.remove();
      const refs=reader?.drafted(item.id,value);
      if(!refs&&!OpinionDrafts.get(draftKey(item)))return;
      const marker=doc.createElement('span');marker.className='mi-draft-marker';
      marker.textContent=refs?'引用待补交':'有草稿';row.querySelector('strong').after(marker);
    }
    const action=(parent,text,handler)=>{
      const button=doc.createElement('button');button.type='button';button.textContent=text;
      button.onclick=()=>{if(!busy&&loaded&&context===value&&section.isConnected)handler()};
      parent.append(' ',button);
    };
    if(data.hint)box.append(data.hint);
    for(const item of data.items){
      const notes=(item.primary?item.merged_reviews:item.items)||[];
      if(item.primary&&!primaryInfo&&!item.disputed)continue;
      const row=doc.createElement('div'),title=doc.createElement('strong');
      row.className='mi-matter';row.dataset.matter=item.id;
      title.textContent=(item.primary?'主事项 · ':'')+item.label;
      row.append(title);
      if(item.floor)row.append(' ',miFloorLink(topicId,item.floor,'#'+item.floor));
      if(item.disputed)row.append(' · 有分歧');
      if(item.hint)row.append(' · '+item.hint);
      if(!item.primary&&Object.keys(item.votes||{}).length){
        const total=doc.createElement('p');total.className='muted';
        total.textContent='本项有效表态 · '+Object.entries(item.votes).map(([name,n])=>name+' '+n+' 票').join(' · ');
        row.append(total);
      }
      if(item.suggestion_conflict)row.append('建议金额或币种有分歧，请单独核对。');
      if(item.suggestion_missing)row.append(item.suggestion_missing+' 人同意但未指定金额，不按全额计算。');
      for(const review of notes){
        const line=doc.createElement('p');line.className='pre-wrap';
        const linked=item.primary||review.original_kind;
        const status=!review.decision?'':review.needs_review?'待本人复核，不计票':
          linked&&review.needs_review===false?'已复核，原意见不计入目标票数':'';
        line.textContent=[review.username,fmtDate(review.updated_at),review.decision||'仅留言',paymentSuggestionLabel(review),
          data.kinds?.[review.original_kind],linked?'归并意见，未转票':'',status].filter(Boolean).join(' · ')+
          (review.note?'\n'+review.note:'');
        row.append(line);
      }
      if(item.history?.length){
        const history=doc.createElement('details'),summary=doc.createElement('summary');
        summary.textContent='本项历史意见 · '+item.history.length+' 条，不计票'+
          (item.history.some(r=>r.origin_week)?' · 含上期意见':'');history.append(summary);
        for(const old of item.history){
          const line=doc.createElement('p');line.className='pre-wrap';
          line.textContent=[old.origin_week?'上期意见，不计本期票 · '+reviewWeekLabel(old.origin_week):'',
            old.username,fmtDate(old.updated_at),data.kinds?.[old.original_kind],
            old.decision||'仅留言',paymentSuggestionLabel(old)].filter(Boolean).join(' · ')+(old.note?'\n'+old.note:'');
          history.append(line);
        }
        row.append(history);
      }
      if(!item.primary)markDraft(item,row);
      const supported=supportsMatter(item);
      if(!supported&&!item.primary)row.append(' · 暂不支持此事项，请刷新后核对。');
      if(writable&&supported&&!item.primary&&!item.read_only){
        if(data.can_vote||data.can_comment)action(row,data.can_vote?'评审此项':'对此项留言',()=>{
          if(!reader?.choose(item.id))edit('vote',item);
        });
        if(data.can_merge&&item.merge_targets?.length)action(row,'预览归并',()=>edit('merge',item));
      }
      box.append(row);
    }
    for(const mark of corrections){
      const line=doc.createElement('p');
      line.append(miFloorLink(topicId,mark.floor,'#'+mark.floor),
        mark.dismissed?' · '+mark.actor+' 已标记为问题误报':' · 自动识别为申请人问题');
      action(line,mark.dismissed?'撤销误报标记':'标记问题误报',()=>{
        const label=mark.dismissed?'恢复问题提醒':'取消问题提醒';
        if(doc.defaultView.confirm('为全体委员'+label+'（第 '+mark.floor+' 楼）？只对当前版本生效，可撤销。'))
          submit({action:mark.action,floor:mark.floor,version:data.version});
      });
      box.append(line);
    }
    if(writable&&data.can_discover){
      action(box,'查找申请人新楼层',()=>submit({action:'discover',version:data.version}));
      box.append(' 主动登记遗漏申请可能暂停原票计票，并触发委员复核。');
    }
    if(writable&&data.can_propose&&data.floors?.length)action(box,'补充评审事项',()=>edit('propose'));

    if(!writable||!(data.can_vote||data.can_comment))return null;
    openMatter=(item,host)=>{
      if(context===value&&!item.primary&&!item.read_only&&supportsMatter(item)&&!globalThis.SparkMeeting?.locked())
        return edit('vote',item,host);
    };
    return restoreMatter;

    // A new primary round does not necessarily change an independent matter.
    // Move an exact-version draft only at the author's request, never across subjects.
    function restoreMatter(item,id,draft){
      if(busy||!loaded||context!==value||!section.isConnected||!sameSessionIdentity(session,state.session)||
          globalThis.SparkMeeting?.locked()||item.version!==draft.base.version)return;
      if(!supportsMatter(item))return setStatus('暂不支持此事项，请先复制草稿。');
      const next=draftKey(item);
      if(OpinionDrafts.get(next))return setStatus('本项已有本轮草稿，请先打开该项核对。');
      const moved=OpinionDrafts.set(next,draft);
      if(moved)OpinionDrafts.set(id,null);
      box.open=true;
      if(!reader?.choose(item.id))edit('vote',item);
      return moved;
    }
    function edit(type,item,host){
      const doc=section.ownerDocument;
      const dialog=doc.createElement(host?'div':'dialog'),form=doc.createElement('form');
      dialog.className=host?'mi-matter-dialog mi-reader-inline':'comment-dialog live-dialog mi-matter-dialog';
      const title=type==='propose'?'补充评审事项':type==='merge'?'预览归并':'评审此项';
      dialog.setAttribute('aria-label',title);
      if(!host)dialog.innerHTML='<h3>'+title+'</h3>';
      if(type!=='vote')dialog.append(reviewWeekLabel(week)+' · 项目 #'+topicId+(item?' · '+label(item):''));
      dialog.append(form);
      const choose=(text,options,optional=false)=>{
        const field=doc.createElement('label'),select=doc.createElement('select');
        field.append(text,select);form.append(field);select.required=!optional;
        for(const [id,name] of [['',optional?'仅留言':'请选择'],...options]){
          const option=doc.createElement('option');option.value=id;option.textContent=name;select.append(option);
        }
        return select;
      };
      let payload,writing;
      if(type==='propose'){
        const floor=choose('申请人楼层',data.floors.map(n=>[n,'#'+n]));
        const kind=choose('事项类型',Object.entries(data.kinds));
        form.append('仅添加事项，提交后可单独表态。其他人的选择保持不变。');
        payload=()=>({action:type,floor:Number(floor.value),kind:kind.value,version:data.version});
      }else if(type==='merge'){
        const targets=data.items.filter(t=>item.merge_targets.includes(t.id));
        const to=choose('归入事项',targets.map(t=>[t.id,label(t)]));
        const preview=doc.createElement('p');preview.className='pre-wrap';form.append(preview);
        to.onchange=()=>{
          const target=targets.find(t=>t.id===to.value);
          preview.textContent=target?label(item)+' → '+label(target)+'\n'+
            (item.items||[]).map(r=>r.username+' · '+(r.decision||'仅留言')+' '+(r.note||'')).join('\n')+
            '\n保留原记录，原票不自动计入目标事项，需由本人复核。':'';
        };
        payload=()=>({action:type,id:item.id,target:to.value,version:data.version});
      }else{
        const choice=data.can_vote?choose('本项表态',item.choices.map(c=>[c,c]),true):null;
        if(item.kind==='payment')showFunds(form,item,value.execution,topicId);
        writing=matterEditor(form,choice,item,ownReview(item),draftKey(item),label(item),topicId,week,value.number,
          choose,value.execution,()=>!host&&reader?.drafted(item.id));
        payload=writing.payload;
      }
      form.insertAdjacentHTML('beforeend','<p role="alert"></p><div class="actions">'+
        '<button type="button" class="live-cancel">取消</button><button class="primary" type="submit">'+
        (type==='merge'?'确认归并':type==='propose'?'添加事项':'提交本项意见')+'</button></div>');
      if(type==='vote'&&!host)form.querySelector('[role=alert]').textContent=reader?.referencesLeft(item.id)||'';
      form.querySelector('.live-cancel').onclick=()=>{
        const refs=writing&&reader?.drafted(item.id);
        if((host||refs)&&!doc.defaultView.confirm(refs?'丢弃本事项未提交的意见和引用？':'丢弃本事项未提交的草稿？'))return;
        writing?.discard();
        if(writing)reader?.discardReferences(item.id);
        if(host)reader.resetEditor();else dialog.close();
      };
      if(writing)form.querySelector('.live-cancel').textContent='丢弃草稿';
      dialog.oncancel=event=>{if(busy)event.preventDefault()};
      const refreshMarker=()=>{
        if(writing){
          const row=[...box.querySelectorAll('.mi-matter')].find(row=>row.dataset.matter===item.id);
          if(row)markDraft(item,row);
        }
      };
      form.onsubmit=event=>{
        event.preventDefault();
        if(!form.isConnected||form.querySelector('[type=submit]').disabled)return;
        const refs=type==='vote'?reader?.referencePatch(item.id):undefined;
        if(refs===null)return;
        const request=payload(Boolean(refs));
        if(!request)return;
        if(refs)Object.assign(request,refs);
        if(type==='vote'&&!request.decision&&!request.note.trim()){
          form.querySelector('[role=alert]').textContent='请选择表态或填写留言。';return;
        }
        if(request.decision===''&&writing?.decision){
          confirmOpinionWithdrawal(dialog,label(item),writing.original,writing.retain,()=>submit(request,dialog));
          return;
        }
        if(request.suggested_amount===''&&!doc.defaultView.confirm('撤回本人原建议金额并提交本次意见？'))return;
        submit(request,dialog);
      };
      const restoreFocus=globalThis.SparkReviewFocus?.select(item?.id||'');
      if(host){
        host.append(dialog);
        writing.init(dialog);
        return ()=>{restoreFocus?.();refreshMarker()};
      }
      dialog.onclose=()=>{dialog.remove();restoreFocus?.();refreshMarker()};
      doc.body.append(dialog);dialog.showModal();
      writing?.init(dialog);
    }
    async function submit(request,dialog){
      if(busy)return;
      let stopped=false;
      const warn=(message,stop=false)=>{
        if(!dialog)return setStatus(message);
        if(!dialog.isConnected){
          if(sameSessionIdentity(session,state?.session))
            toast('项目 #'+topicId+' 的事项尚未确认提交。草稿已保留，请回到原项目刷新意见。',true);
          return;
        }
        dialog.querySelector('[role=alert]').textContent=message;
        if(stop){stopped=true;dialog.querySelector('[type=submit]').disabled=true}
      };
      const current=()=>section.isConnected&&context===value&&loaded&&sameSessionIdentity(session,state.session)&&
        !globalThis.SparkMeeting?.locked();
      if(!current())return warn('当前项目或身份已变化，请保留输入后重新打开项目。',true);
      busy=true;controls();
      if(!dialog)setStatus('正在核对申请人楼层…');
      const fields=dialog?.querySelectorAll('button,textarea,select,input')||[];
      fields.forEach(field=>field.disabled=true);
      const revision=agreementSlot?.dataset.revision;
      try{
        const result=await api('/api/meeting-items/matters',{method:'POST',
          body:JSON.stringify({topic_id:topicId,week,...request})});
        if(!current()||result.username!==value.username||result.topic_id&&String(result.topic_id)!==topicId||
            result.week&&result.week!==week){
          warn('提交结果请回原项目核对，未替换当前页面。',true);return;
        }
        const voted=request.action==='vote'&&data.items.find(item=>item.id===request.id);
        const submitted=voted&&result.matters?.items?.find(item=>item.id===request.id);
        if(submitted&&request.references)window.SparkReferences?.saved(request.references);
        if(ownReview(submitted))OpinionDrafts.set(draftKey(voted),null);
        dialog?.close?.();show(result,revision);
        if(submitted){
          const row=[...section.querySelectorAll('.mi-matter')].find(row=>row.dataset.matter===voted.id);
          const receipt=reader?.receiptFor(voted.id)||row;
          if(receipt)opinionReceipt(receipt,label(voted),ownReview(voted),ownReview(submitted));
          reader?.next(receipt?.querySelector('.mi-opinion-receipt'));
        }
        setStatus(voted?label(voted)+' 的意见已提交。'+(reader?.referencesLeft(voted.id)||''):{propose:'已补充事项，请单独评审',merge:'已归并，原票未转投',discover:'已核对申请人楼层',
          dismiss_question:'已标记问题误报，可撤销',restore_question:'已恢复问题提醒'}[request.action]);
        refreshRecords('meeting-items');
      }catch(error){
        const stale=error.sessionChanged||[401,403,409].includes(error.status);
        if(stale&&dialog?.matches('.mi-reader-inline')&&dialog.isConnected)reader?.failed(error);
        warn(submitError(error,request.action==='vote'&&dialog?.matches('dialog')),stale);
      }finally{
        fields.forEach(field=>field.disabled=stopped&&field.type==='submit');
        busy=false;controls();
      }
    }
  }
  function showHistory(value){
    section.querySelector('.mi-rounds')?.remove();
    section.querySelector('.mi-last-own')?.remove();
    if(!['pending','in_progress'].includes(value.bucket))return;
    const rounds=new Map(),current=new Map();
    for(const r of state?.records||[]){
      if(r.topic_id!==topicId||r.week>week)continue;
      for(const old of r.past_rounds||[]){
        if(old.bucket===value.bucket){
          rounds.set(old.number,old);
          if(r.week===week&&old.number<value.number)current.set(old.number,old);
        }
      }
      if(r.phase===value.bucket&&r.round_number<value.number&&r.opinions?.length&&!rounds.has(r.round_number))
        rounds.set(r.round_number,{items:r.opinions,floor:r.current_floor,reason:reviewWeekLabel(r.week)});
    }
    if(!rounds.size)return;
    // My own words from the last round belong next to the editor, not below the page.
    const own=[...current].sort((a,b)=>b[0]-a[0]).map(([n,old])=>[n,old.items.find(i=>i.username===value.username)]).find(r=>r[1]);
    if(own&&!value.items?.some(i=>i.username===value.username)&&!pendingPrimaryReview(value)){
      const line=document.createElement('p'),note=own[1].note||'';line.className='mi-last-own muted pre-wrap';
      line.textContent='你在第 '+own[0]+' 轮的意见 · '+voteLabel(own[1],'仅留言')+(note?'\n'+note.slice(0,160)+(note.length>160?'…':''):'');
      section.querySelector('.mi-current-vote').before(line);
    }
    const history=document.createElement('details'),summary=document.createElement('summary');
    history.className='mi-rounds';summary.textContent='历次快速评审 · '+rounds.size+' 轮';
    history.append(summary);
    for(const [n,old] of [...rounds].sort((a,b)=>b[0]-a[0])){
      const line=document.createElement('p');line.className='pre-wrap';
      if(TalkBrief.number(old.floor))line.append(miFloorLink(topicId,old.floor,'#'+old.floor),' · ');
      line.append('第 '+n+' 轮 · '+old.reason+'\n'+opinionLines(old.items));
      history.append(line);
    }
    restart.before(history);
  }
  const show=(value,agreementRevision)=>{
    // A slow opinion response cannot replace a newer live card or another project's agreement.
    if(agreementSlot&&pane.contains(agreementSlot)&&agreementRevision===agreementSlot.dataset.revision){
      const agreement=value.execution?.update_agreement;
      if(agreement||value.bucket!=='in_progress'){
        globalThis.MinutesTable?.refreshAgreement?.(pane,value.bucket==='in_progress'?agreement:null,topicId);
      }
    }
    section.dataset.materialVersion=value.materials?.version||'';
    section.dataset.round=String(value.number);
    section.dataset.scene=value.execution?.scene||value.bucket||'';
    globalThis.SparkReviewFocus?.reviewed(section);
    if(key&&context.number!==value.number)meetingOpinionEdits.delete(key);
    key=JSON.stringify([value.username,week,topicId,value.number]);
    const quick=['pending','in_progress'].includes(value.bucket);
    section.querySelector('h3').textContent=quick?'委员会快速评审':'委员会会前意见';
    showHistory(value);
    // Reloading opinions alone does not adopt a preview. Keep only the hold
    // for this editor and basis, never the preview text or its approval token.
    checkPending=value.topic_check?value.topic_check.outcome==='review':
      checkPending&&value.username===context.username&&value.number===context.number&&
      value.materials?.basis_floor===context.materials?.basis_floor&&value.materials?.version===context.materials?.version;
    context=value;restart.hidden=value.period_closed||!value.can_restart||globalThis.SparkMeeting?.locked();
    const weekLine=section.querySelector('.mi-opinion-week');
    weekLine.replaceChildren();
    showPeriod(value,weekLine);
    const restoreMatter=showMatters(value,section.querySelector('.mi-period')||weekLine);
    if(quick&&TalkBrief.number(value.floor)&&!pane.querySelector('.mi-update a[href$="/'+value.floor+'"]'))
      weekLine.append(miFloorLink(topicId,value.floor,'申请人 #'+value.floor),' · ');
    weekLine.append(reviewWeekLabel(week)+' · 第 '+value.number+' 轮 · ',
      value.closed?'本轮已发布':value.warning||value.change||'供委员参考');
    rules=value.ballot_rules||state?.ballot_rules||{};
    const oldCard=section.querySelector('.execution-card');
    oldCard?.remove();
    sceneControls=null;
    const info=value.execution;
    if(value.bucket==='in_progress'&&info&&globalThis.MinutesTable?.reviewCard){
      const settings=!value.period_closed&&(state?.can_confirm_week??state?.session?.role==='operator')?
        ()=>{if(!busy)openExecutionSettings(section.ownerDocument,topicId,loadOpinions)}:null;
      const card=MinutesTable.reviewCard(info,topicId,settings,agreementSlot,oldCard);
      if(!value.period_closed)renderSceneEditor(card,value);
      section.prepend(card);
    }
    if(value.bucket==='in_progress'&&info){
      const labels=info.choices||rules.execution?.[info.scene];
      if(labels?.length&&!info.legacy)rules={primary:labels,options:{}};
    }
    canVote=!value.period_closed&&value.can_vote===true&&Boolean(rules.primary);
    const member=forumMember(state?.session);
    preview=!value.period_closed&&value.can_vote===false&&member==='xingtianchunyan'&&value.username===member&&!value.closed&&
      ['operator','administrator','approver'].includes(state.session.role)&&
      (!currentAgendaWeek||week===currentAgendaWeek||week===miDetailsByTopic.get(topicId)?.item?.review_week)&&Boolean(rules.primary?.length);
    previewStatus.textContent='';
    const own=value.items.find(item=>item.username===value.username);
    prior=own;
    // Require an explicit choice for a changed basis or a live meeting.
    // Notes alone preserve the origin of an inherited ballot.
    requiresVote=Boolean(canVote&&own?.decision&&own.origin_week&&(
      own.needs_review||value.warning||value.pending_reviewers?.includes(value.username)||
      globalThis.SparkMeeting?.locked()||globalThis.SparkMeeting?.joinedHere()));
    const main=value.matters?.items?.find(item=>item.primary);
    const labels={pending:'待定项目',submitted:'已提交项目',pre_review:'预审项目',progress:'日常项目跟进',
      milestone:'阶段交付评审',final:'最终交付评审'};
    target=main?.label||labels[info?.scene]||labels[value.bucket]||'主事项';
    const floor=main?.floor||info?.request_floor||value.floor;
    if(floor)target+=' · #'+floor;
    // The latest routine update can move without opening a round. Specific
    // requests (including questions classified as progress) keep their own IDs.
    const routine=main?.kind==='progress'&&info?.scene==='progress'&&!info.legacy&&
      Array.isArray(info.requests)&&!info.requests.length;
    subject='primary:'+(routine?'routine-progress':main?.id||info?.scene||value.bucket||'');
    draftId=OpinionDrafts.key(value.username,topicId,week,value.number,subject);
    unknown=Boolean([info?.scene,main?.kind].some(kind=>kind&&!info?.legacy&&!['progress','milestone','final'].includes(kind))||
      value.bucket&&!['pending','pre_review','submitted','in_progress'].includes(value.bucket));
    if(unknown)canVote=preview=requiresVote=false;
    save.parentElement.querySelector('.mi-opinion-receipt')?.remove();
    if(!compose)compose=opinionComposer(section,editor,topicId,week,value.number,target);
    const head=section.querySelector('.mi-editor-head');
    head.firstChild.textContent=target;
    head.lastChild.textContent='项目 #'+topicId+' · '+reviewWeekLabel(week)+' · 第 '+value.number+' 轮';
    jump.hidden=Boolean(value.closed||value.period_closed);
    jump.firstChild.textContent=unknown?'查看意见':'写意见';
    const others=value.matters?.items?.filter(item=>!item.primary).length||0;
    jump.lastChild.hidden=!others;
    jump.lastChild.textContent='其他事项 · '+others+(globalThis.SparkMeeting?.locked()?'（会后评审）':'');
    const current=section.querySelector('.mi-current-vote');
    const pendingMaterials=needsMaterials(value);
    const mustReview=requiresVote||own?.needs_review;
    const previous=!own?.decision&&pendingPrimaryReview(value);
    current.textContent=unknown?'暂不支持此评审场景，请刷新后核对。':
      pendingMaterials&&!value.period_closed&&!value.closed?
        '主事项材料待核对。可以先写，更新材料后再提交。'+(own?.decision&&value.suspended?'你的原票暂不计入。':'')+
        (globalThis.SparkMeeting?.locked()?'请与主持人确认是否跳过此项，会后更新再评审。':
          value.can_check_topic&&value.materials?
            (value.topic_check?.outcome==='review'?
              (value.can_refresh_topic?'请核对楼层后点「采用本项目材料」。':'请联络员核对并采用材料，再刷新意见。'):
              '请在上方点「检查本项目更新」。'):
          !Object.hasOwn(value,'can_check_topic')&&value.can_refresh_topic&&value.materials?'请在上方点「更新本项目材料」。':
          '可在会议页点「更新已知项目的跟帖」批量更新，或请联络员更新。完成后点「刷新意见」核对。'):
      previous?(own?.note?'留言已提交，':'')+'本项待你复核。第 '+previous.number+' 轮你选择了「'+
        voteLabel(previous.item)+'」，旧票不计入本轮。请核对材料后重新表态。'+(previous.item.note?'\n当时的留言：'+previous.item.note:''):
      own?(mustReview?'原票待复核 · ':own.origin_week?'沿用 '+reviewWeekLabel(own.origin_week)+' · ':'已提交 · ')+
        voteLabel(own,'仅留言')+(requiresVote?'。请核对材料后重新表态，补留言不能代替复核。':
          own.decision&&own.origin_week&&!mustReview?'。只补留言会保留这个表态。':''):'';
    current.hidden=!current.textContent;
    saved={decision:mustReview?'':own?.decision||'',note:own?.note||'',budget:mustReview?'':own?.budget||'',
      basis:!mustReview&&own?.decision==='部分通过并结项'&&own.budget?own.budget_basis||'legacy':'',
      scene:info?.scene,material:value.material,requiresVote,routineFloor:routine?String(floor||''):undefined};
    let pending=meetingOpinionEdits.get(key);
    if(pending?.draftId!==draftId)pending=OpinionDrafts.get(draftId);
    if(value.closed)pending=null;
    reusedRound=pending?.reusedRound;
    if(pending)stageLocal(pending);
    else meetingOpinionEdits.delete(key);
    // The server may have committed a write whose response never reached this editor.
    if(pending&&own&&!own.origin_week&&!own.needs_review&&!value.suspended&&pending.base.scene===saved.scene&&
        pending.base.routineFloor===saved.routineFloor&&matchesSaved(pending)){
      committed(pending,own);
      pending=null;
      globalThis.SparkMeeting?.busyChanged();
    }
    showPreviousDrafts(section,value,topicId,week,draftId,value.closed||value.period_closed?null:(draft,round)=>{
      if(busy||editor.disabled||editor.readOnly||context!==value)return;
      if(editor.value.trim()&&editor.value!==draft.note&&!section.ownerDocument.defaultView.confirm('用这段留言替换当前输入？'))return;
      reusedRound=round;
      editor.value=draft.note;stage();goTo(editor,section.querySelector('.mi-editor-head'));
      setStatus('已复制留言，请核对本轮表态。改写留言或旧稿另有表态、金额时，原稿会保留。');
    },restoreMatter);
    SparkEdits.sync();
    // A refresh or a return to this project must not rebase unsent edits onto a newer ballot.
    conflict='';editBase=pending?.base||saved;
    comparison.querySelector('p').textContent=stale()?[
      moved()?'日常跟进已从 #'+editBase.routineFloor+' 更新到 #'+saved.routineFloor+'，请核对新楼和原草稿。':
        '本人意见或材料已变化，请核对已提交的版本。',
      own?describeCommitteeOpinion(own):'当前没有已提交的意见。',
      editBase.scene===saved.scene?'保留修改时，仅合入本页改过的留言或表态。仍需手动提交。':
        '评审事项已变化。请先复制未提交的文字，再载入已保存意见。'
    ].join('\n'):'';
    const vote=pending&&editBase.scene===saved.scene?pending:saved;
    ownDecision=canVote&&!(requiresVote&&stale())?vote.decision:'';
    amount.value=ownDecision?vote.budget:'';
    setBasis(vote.basis);
    editor.value=pending?.note??saved.note;
    globalThis.SparkVoice?.attachOpinion({section,editor,topicId,week,key,value:value.period_closed?{...value,closed:true}:value});
    renderBallot();
    tally.hidden=!Object.keys(value.votes||{}).length;
    const carried=value.items.some(row=>row.origin_week&&row.decision);
    const tallySource=carried?(value.warning&&!value.closed?'票数含待复核的沿用票':'票数含沿用票'):'已提交';
    tally.textContent=tallySource+' · '+tallyLabel(value)+(value.majority?' ｜ 多数意见 · '+value.majority:
      Object.keys(value.votes||{}).length>1?' ｜ 待讨论':' ｜ 未达两票');
    list.replaceChildren();
    for(const item of value.items){
      const row=document.createElement('li'),heading=document.createElement('strong');
      heading.textContent=item.username+(item.username===value.username?'（我）':'')+' · '+voteLabel(item,'已留言')+' · '+(item.origin_week?'沿用 '+reviewWeekLabel(item.origin_week):fmtDate(item.updated_at));
      if(value.suspended&&item.decision)heading.append(' · 待本人复核，不计票');
      row.append(heading);
      if(item.note){
        const note=document.createElement('p');note.className='pre-wrap';note.textContent=item.note;row.append(note);
      }
      list.append(row);
    }
    if(!value.items.length){
      const empty=document.createElement('li');empty.className='muted';
      empty.textContent=value.period_reviews?.length||value.matters?.items?.length?'主事项尚无新意见':'暂无委员意见';
      list.append(empty);
    }
    reader?.update(value);
  };
  async function loadOpinions(){
    busy=true;setStatus('读取中…');controls();
    try{
      const revision=agreementSlot?.dataset.revision;
      const query=new URLSearchParams({topic_id:topicId,week});
      const value=await api('/api/meeting-items/opinions?'+query);
      if(!sameSessionIdentity(session,state.session)||context.username&&value.username!==context.username||
          session.committee_member===true&&value.username!==forumMember(session)){
        throw Object.assign(Error('登录身份已变化，请先复制未提交的文字，再刷新工作台。'),{sessionChanged:true});
      }
      if(meetingOpinionEdits.has(key)&&(value.closed||value.number!==context.number)){
        if(!section.isConnected)return;
        const reason=value.closed?'本轮已发布':'评审轮次已变化';
        if(!section.ownerDocument.defaultView.confirm(reason+'。原草稿仅在原账号下保留，可在编辑框上方查看，表态需重选。现在刷新？')){
          conflict=reason+'。请先复制未提交的内容，再刷新意见。';
          setStatus();
          return;
        }
        meetingOpinionEdits.delete(key);
        globalThis.SparkMeeting?.busyChanged();
      }
      if(context.number&&context.number!==value.number)await refreshRecords('meeting-items');
      show(value,revision);
      loaded=true;setStatus();
    }catch(error){loaded=false;setStatus(error.message);reader?.failed(error)}
    finally{busy=false;controls()}
  }
  async function saveOpinion(){
    if(busy||!loaded||conflict||stale()||save.disabled||!section.isConnected)return;
    if(!sameSessionIdentity(session,state?.session))return setStatus('登录身份已变化，请复制意见后重新打开。');
    const submitted=meetingOpinionEdits.get(key);
    const note=editor.value,decision=canVote?ownDecision:'';
    if(requiresVote&&!decision)return setStatus('请核对材料并重新表态。');
    if(!decision&&!note.trim()){setStatus('请选择表态或填写意见');return}
    const unchanged=sameBallot();
    const refs=reader?.referencePatch('primary');
    if(refs===null)return;
    const same=note.trim()===saved.note.trim(),confirming=prior?.origin_week&&canVote&&same&&!refs;
    if(unchanged&&prior&&same&&!confirming&&!refs)return setStatus('已保存，没有新的修改');
    if(refs&&unchanged&&prior&&same&&!note.trim())return setStatus('请写一句留言再更新引用，原表态会保留。');
    if(unchanged&&!note.trim()&&!confirmEmptyNote(section.ownerDocument))return;
    const noteOnly=unchanged&&!confirming&&Boolean(note.trim());
    const extra=noteOnly?{}:{decision};
    // A legacy client also sends the selected vote when editing a note.
    // Only an explicit action in this editor may supersede an inherited vote.
    if(!noteOnly&&canVote&&prior?.origin_week&&context.carried_confirmation_required===true)
      extra.confirm_carried=true;
    if(!noteOnly&&canVote&&context.execution?.scene&&!context.execution.legacy){
      Object.assign(extra,{review_scene:context.execution.scene,budget:proposed()});
    }
    if(extra.budget&&partial){
      const meta=partial.proposal();
      if(meta.error){setStatus(meta.error);amount.focus();return}
      Object.assign(extra,meta);
    }
    if(extra.budget&&!MinutesTable.validFunding(extra.budget)){setStatus('建议拨款请填写立项总额的百分比或美元金额');amount.focus();return}
    busy=true;setStatus('保存中…');controls();
    try{
      const revision=agreementSlot?.dataset.revision;
      const value=await api('/api/meeting-items/opinions',{method:'POST',body:JSON.stringify({
        topic_id:topicId,week,note,number:context.number,material:editBase.material,...extra,...refs,
        ...globalThis.SparkMeeting?.opinionGuard?.(topicId,week,context.number,context.items.find(i=>i.username===context.username))
      })});
      if(!sameSessionIdentity(session,state?.session)||value.username!==context.username||
          value.topic_id&&String(value.topic_id)!==String(topicId)||value.week&&value.week!==week||value.number!==context.number){
        conflict='提交结果请回原项目和轮次核对。';setStatus();return;
      }
      const before=prior;
      if(refs)window.SparkReferences?.saved(refs.references);
      if(meetingOpinionEdits.get(key)===submitted)committed(submitted,value.items?.find(row=>row.username===value.username));
      globalThis.SparkMeeting?.busyChanged();
      if(section.isConnected){
        show(value,revision);
        setStatus(meetingOpinionEdits.has(key)?'':'已提交');
        opinionReceipt(save.parentElement,target,before,prior);
        const receipt=save.parentElement.querySelector('.mi-opinion-receipt');
        if(receipt&&noteOnly&&!prior?.needs_review&&
           (prior?.origin_week&&value.warning||!prior?.decision&&pendingPrimaryReview(value)))
          receipt.append(' · 本项仍待你复核');
        if(receipt&&!reader?.next(receipt)&&!jump.lastChild.hidden&&!globalThis.SparkMeeting?.locked()){
          const next=receipt.ownerDocument.createElement('button');
          next.type='button';next.textContent='查看其他事项';next.onclick=()=>{
            if(!reader?.choose())jump.lastChild.click();
          };
          receipt.append(' ',next);
        }
      }
      refreshRecords('meeting-items');
    }catch(error){
      if(!section.isConnected&&sameSessionIdentity(session,state?.session)){
        toast('项目 #'+topicId+' 的意见尚未确认提交。请回到该项目刷新核对，草稿已保留。',true);
      }
      if(error.sessionChanged||[401,403,409].includes(error.status))reader?.failed(error);
      if(error.status===409){
        conflict=error.message+(error.message.includes('刷新意见')?'':' 请先点「刷新意见」核对后再提交。');
        setStatus();
      }else setStatus(submitError(error));
    }
    finally{busy=false;controls()}
  }
  editor.oninput=stage;
  amount.oninput=stageBallot;
  previewSubmit.onclick=()=>{
    if(!preview||busy||!loaded||context.closed||!ownDecision)return;
    const budget=proposed();
    if(budget&&!MinutesTable.validFunding(budget)){previewStatus.textContent='建议拨款请填写立项总额的百分比或美元金额';amount.focus();return}
    const meta=partial?.proposal()||{};
    if(meta.error){previewStatus.textContent=meta.error;return}
    previewStatus.textContent='本地预览 · '+ownDecision+(budget?' · '+(globalThis.PartialSettlement?.label({decision:ownDecision,budget,...meta})||budget):'')+'，未保存，不计票。';
  };
  reload.onclick=loadOpinions;
  save.onclick=event=>{
    if(event.detail>1)return;
    if(saved.decision&&!ownDecision&&canVote){
      confirmOpinionWithdrawal(section,target,voteLabel(prior),()=>{
        ownDecision=saved.decision;amount.value=saved.budget;setBasis(saved.basis);
        stage();editor.focus();
      },saveOpinion);
      return;
    }
    saveOpinion();
  };
  loadOpinions();
}
function miDetailWeek(item){
  return item?.detailWeek||item?.review_week||currentAgendaWeek||reviewWeekKey(new Date().toISOString());
}
function miSelectionKey(item,label,weekly){
  const execution=item.execution;
  return JSON.stringify([item.post_id||item.topic_id,label,miDetailWeek(item),Boolean(item.fromReview),
    weekly?.entries?.length,item.latest_op_floor,item.archived,item.materials?.version,
    execution?.scene,execution?.request_floor,execution?.request_hash,item.latest_op_content,item.ai_summary]);
}
function showMiDetail(item,label,weekly,taskDetail){
  if(globalThis.SparkMeeting?.locked())return false;
  const pane=miDetailBody;
  pane.replaceChildren();
  const preReview=label===MEETING_BUCKET_LABELS.pre_review,topicId=item.post_id||item.topic_id;
  pane.dataset.topic=String(topicId);
  globalThis.SparkReviewFocus?.attach(String(topicId),miDetailWeek(item));
  pane.dataset.fromReview=String(Boolean(item.fromReview));
  pane.dataset.reviewOptional=String(Boolean(item.review_optional??recordFor(topicId,miDetailWeek(item))?.review_optional));
  setMiDetailWindowStatus('');
  pane.dataset.quick=String(!item.archived&&!item.fromReview);
  pane.dataset.preReview=String(preReview);
  miDetailSelection=miSelectionKey(item,label,weekly);
  const weeklyRows=(weekly?.entries||[]).map(entry=>({
    summary:entry.summary,
    floors:[...new Set((entry.links||[]).filter(source=>
      source.topic_id==null||String(source.topic_id)===String(topicId))
      .map(source=>TalkBrief.number(source.floor??1)).filter(Boolean))]
  }));
  const latest=TalkBrief.number(item.latest_op_floor);
  const floors=new Set([...weeklyRows.flatMap(row=>row.floors),latest].filter(floor=>floor>1));
  showMiTopicHeader(item.title,item.url,[...floors].sort((a,b)=>a-b));
  miDetailPanel.scrollTop=0;
  const line=(tag,text)=>{
    const node=document.createElement(tag);node.textContent=text;pane.append(node);return node;
  };
  line('p',['分类：'+label,item.author?'作者：'+item.author:''].filter(Boolean).join(' · ')).className='muted';
  const agreementSlot=document.createElement('div');
  agreementSlot.className='mi-agreement-slot';
  agreementSlot.hidden=true;
  pane.append(agreementSlot);
  globalThis.MinutesTable?.refreshAgreement?.(pane,item.execution?.update_agreement,topicId);
  if(!item.archived&&!item.fromReview){
    globalThis.CommitteeTasks?.focus(pane,String(topicId),miDetailWeek(item),taskDetail);
    const notice=agendaNotice(item,recordFor(topicId,miDetailWeek(item)));
    if(notice.label||notice.hint)
      line('p',[notice.label,notice.hint].filter(Boolean).join(' · ')).className='mi-agenda-hint';
  }
  if(item.latest_op_content||item.ai_summary||latest){
    const update=line('p','');update.className='mi-update';
    const excerpt=TalkBrief.brief(item.ai_summary)||TalkBrief.brief(item.latest_op_content);
    update.append(latest?miFloorLink(topicId,latest,'申请人更新 #'+latest):'申请人更新',' ',excerpt);
    if(item.overdue_7d)line('p','委员会回复超 7 天未收到发帖人回应').className='wm-hint';
  }
  const archive=(state?.records||[]).filter(r=>r.topic_id===String(topicId)&&r.week<=miDetailWeek(item));
  if(archive.length){
    const history=document.createElement('details');
    history.innerHTML='<summary>项目记录 · '+archive.length+' 周</summary>'+archive.map(recordDetails).join('');
    for(const link of history.querySelectorAll('.record-link'))link.onclick=handleMiTalkLink;
    pane.append(history);
  }
  if(item.archived){
    line('p',reviewWeekLabel(item.detailWeek)+' · 仅供核对').className='muted';
    const record=recordFor(topicId,item.detailWeek);
    line('h3','对应周委员意见');
    line('p',record?.opinions?.length?opinionLines(record.opinions):'该周暂无委员意见').className='pre-wrap';
  }else if(topicId)renderMeetingOpinions(pane,String(topicId),miDetailWeek(item));
  if(weeklyRows.length){
    line('h3','本期周报');
    for(const row of weeklyRows){
      const summary=line('p','');summary.className='mi-weekly-line';
      for(const floor of row.floors)summary.append(miFloorLink(topicId,floor,'#'+floor),' ');
      summary.append(TalkBrief.brief(row.summary));
    }
  }
  if(item.url&&!item.archived){
    const actions=document.createElement('div');actions.className='actions';pane.append(actions);
    const button=document.createElement('button');button.type='button';
    button.textContent=preReview?'按委员会评审起草':'用于起草';
    button.onclick=()=>{
      if(meetingDraftBusy||$('#generateDraft').dataset.running)return toast('请等待当前生成完成',true);
      if(!switchView('draft'))return;
      if(setDraftTopic(item.url,{week:miDetailWeek(item),preReview})===null)return;
      if(miDetailWindow){closeMiDetailWindow();window.focus()}
      if(weekly)$('#draftUseWeekly').checked=true;
      if(preReview){
        if($('#draftSupplement').value&&!confirm('按委员会评审起草会清空手动补充内容。继续吗？'))return;
        $('#draftTemplate').value=AUTO_ROLE_TEMPLATE;
        $('#draftMeeting').value='';
        $('#draftSupplement').value='';SparkEdits.sync();
        // A one-click draft must not reuse another member's manually selected writing style.
        $('#draftCharacter').value='';
        updateDraftAction();
        generateDraft({preReview:true});
      }
    };
    actions.append(button);
  }
}
function refreshOpenReview(){
  if(globalThis.SparkMeeting?.locked())return false;
  if(miDetailBody.dataset.quick!=='true')return;
  if(miFollowBlocked())return;
  const detail=miDetailsByTopic.get(miDetailBody.dataset.topic);
  if(detail)showMiDetail(detail.item,detail.label,detail.weekly);
  else{
    miDetailSelection='';
    showMiTopicHeader('','');
    miDetailBody.textContent='项目已移出当前上会列表，请重新选择。';
    delete miDetailBody.dataset.quick;
  }
}
async function refreshMeetingItems(){
  const request=++meetingItemsRequest,session={...state.session},selection=miDetailSelection;
  const current=()=>request===meetingItemsRequest&&sameSessionIdentity(session,state.session);
  const button=$('#miRefresh');
  try{
    button.disabled=true;button.textContent='正在分析…';
    $('#miStatus').textContent='正在获取帖子详情，帖子较多时可能需要几分钟…';
    const scan=await api('/api/meeting-items/refresh',{method:'POST',body:'{}'});
    if(!current())return;
    if(scan.status==='busy'){
      $('#miStatus').textContent=scan.message;
      return toast(scan.message);
    }
    lastMeetingItems=scan;
    if(scan.message)toast(scan.message,scan.status!=='ok');
    await refreshRecords('meeting-items');
    if(!current())return;
    if(selection===miDetailSelection)refreshOpenReview();
    if(scan.status==='failed'||scan.checks&&(!Object.keys(scan.checks).length||
        Object.values(scan.checks).some(check=>check.outcome!=='updated')))return renderMeetingItems();
    $('#miStatus').textContent='正在生成 AI 总结…';
    try{
      const result=await api('/api/meeting-items/summarize',{method:'POST',body:'{}'});
      if(!current())return;
      if(result.items){
        lastMeetingItems.items=result.items;lastMeetingItems.updated_at=result.updated_at;
        // Summaries are added after the first projection. Read them back without
        // adding projects from the unfiltered cache or restarting the round.
        await refreshRecords('meeting-items');
      }else renderMeetingItems();
    }catch(error){renderMeetingItems()} // Summaries are optional.
  }catch(error){toast(error.message,true)}
  finally{button.disabled=false;button.textContent='更新已知项目的跟帖'}
}

/* ============================== Notion / 设置 / 审计 ============================== */
function renderNotion(){const jobs=(state.jobs||[]);const active=jobs.filter(x=>!x.stale);$("#nPending").textContent=active.filter(x=>['queued','partial','ready','needs_input'].includes(x.status)).length;$("#nConflict").textContent=active.filter(x=>x.status==='conflict').length;$("#nVerified").textContent=jobs.filter(x=>x.status==='verified'||x.status==='core_verified').length;const groups=Object.groupBy(jobs,j=>String(j.topic_id||'unknown'));const act=g=>g.some(x=>!x.stale)?0:1;const sorted=Object.entries(groups).sort((a,b)=>act(a[1])-act(b[1])||String((a[1][0]||{}).project_name||a[0]).localeCompare(String((b[1][0]||{}).project_name||b[0])));$("#projectJobs").innerHTML=sorted.map(([k,v])=>projectJobCard(k,v)).join('')||empty('暂无同步作业');renderNotionSources()}
function projectJobCard(topicId,jobs){
  const first=jobs[0]||{}, name=first.project_name||('帖子 '+topicId);
  return `<article class="card"><h3>${esc(name)}</h3><p>${first.applicant?'申请人 '+esc(first.applicant):'&nbsp;'}</p><div class="stack">${jobs.map(j=>jobStatusRow(j,true)).join('')}</div></article>`;
}
const NOTION_SOURCE_NAMES={fund_allocations:'资金分配表 / Fund Allocations',transactions:'交易记录表 / Transactions',ongoing_projects:'进行中项目表 / Ongoing Projects',completed_projects:'已完成项目表 / Completed Projects'};
async function loadNotionOverview(){if(isGuest()||state?.config?.notion_enabled===false)return;try{state.notion_overview=await api('/api/notion/overview');renderNotionSources()}catch(e){/* 未配置 Notion 时静默 */}}
function renderNotionSources(){const diff=$("#notionDifferences");if(diff&&!state.notion_overview?.inspect_only)diff.hidden=true;const el=$("#notionSources"),st=$("#notionOverviewStatus");if(!el)return;const ov=state.notion_overview;const tab=previewTabs[previewActive];if(!ov||!ov.sources||!Object.keys(ov.sources).length){el.innerHTML=empty('尚未检索 Notion 表单，点击预览面板的「只读检查」');if(st)st.textContent='';return}if(st)st.textContent=ov.updated_at?`最后检索：${fmtDate(ov.updated_at)}`:'';if(!tab){el.innerHTML=empty('');return}const k=tab.key,v=ov.sources[k];if(!v){el.innerHTML=empty('该表暂无对账数据');return}el.innerHTML=`<details open><summary>${esc(tab.label)} · ${v.count||0} 行</summary><div class="stack">${(v.rows||[]).map(r=>`<div class="compact-row" data-pid="${esc(notionPageId(r.url))}" data-title="${esc((r.title||r.id||'').trim())}"><a href="${esc(r.url)}" target="_blank" rel="noreferrer">${esc(r.title||r.id)}</a>${r.status?`<span>${esc(r.status)}</span>`:''}</div>`).join('')||empty('空表')}</div></details>`}
function notionPageId(url){const m=String(url||'').toLowerCase().replace(/[^0-9a-f]/g,'').match(/([0-9a-f]{32})/);return m?m[1]:''}
function clearRowHighlight(){document.querySelectorAll('.preview-table tr.row-highlight').forEach(t=>t.classList.remove('row-highlight'))}
function locatePreviewRow(rowEl){clearRowHighlight();const pid=rowEl.dataset.pid||'';const title=(rowEl.dataset.title||'').toLowerCase();const pane=document.querySelector(`#previewFrames .preview-pane[data-pi="${previewActive}"]`);if(!pane)return;const trs=Array.from(pane.querySelectorAll('.preview-table tbody tr[data-row]'));let tr=null;if(pid)tr=trs.find(x=>{const a=x.querySelector('a[href]');return a&&notionPageId(a.getAttribute('href'))===pid});if(!tr&&title)tr=trs.find(x=>{const c=x.querySelector('td');return c&&c.innerText.trim().toLowerCase()===title});if(!tr)return;tr.classList.add('row-highlight');const sc=pane.querySelector('.preview-scroll');if(!sc){tr.scrollIntoView({block:'center'});return}const scRect=sc.getBoundingClientRect(),trRect=tr.getBoundingClientRect();sc.scrollTo({top:sc.scrollTop+trRect.top-scRect.top-sc.clientHeight/2+trRect.height/2,behavior:'auto'})}
/* ============================== Notion 网页预览 ============================== */
// Notion 前端在「外链域」上对公开页渲染 404（平台策略），iframe 嵌 Notion SPA 不可用；
// 改为服务端经匿名数据接口拉 recordMap，本地渲染成表格；双击单元格可核对后手动写回 Notion。
let previewTabs=[],previewLoaded=new Set(),previewActive=0,previewData={};
async function loadNotionPreview(){if(isGuest()||state?.config?.notion_enabled===false)return;try{const v=await api('/api/notion/preview');previewTabs=(v&&v.tabs)||[]}catch(e){previewTabs=[]}renderPreviewTabs()}
function renderPreviewTabs(){const bar=$("#previewTabs"),box=$("#previewFrames");if(!bar||!box)return;previewLoaded=new Set();previewData={};if(!previewTabs.length){bar.replaceChildren();box.innerHTML='<p class="muted preview-empty">未配置预览页面</p>';return}bar.innerHTML=previewTabs.map((t,i)=>`<span class="preview-tab"><button data-pi="${i}" class="${i===0?'active':''}">${esc(t.label)}</button>${t.url?`<a class="preview-open-link" href="${esc(t.url)}" target="_blank" rel="noreferrer" title="在 Notion 中打开">↗</a>`:''}</span>`).join('');box.innerHTML=previewTabs.map((t,i)=>`<div class="preview-pane" data-pi="${i}" style="display:${i===0?'':'none'}"><div class="preview-loading muted">加载中…</div></div>`).join('');bar.querySelectorAll('button').forEach(b=>b.onclick=()=>activatePreview(Number(b.dataset.pi)));activatePreview(0)}
function activatePreview(i){previewActive=i;const bar=$("#previewTabs"),box=$("#previewFrames");if(!bar||!box)return;bar.querySelectorAll('button').forEach(b=>b.classList.toggle('active',Number(b.dataset.pi)===i));box.querySelectorAll('.preview-pane').forEach(p=>{const on=Number(p.dataset.pi)===i;p.style.display=on?'':'none';if(on&&!previewLoaded.has(i)){previewLoaded.add(i);loadPreviewTable(i)}});renderNotionSources()}
async function loadPreviewTable(i,force){const pane=$("#previewFrames")&&$("#previewFrames").querySelector(`.preview-pane[data-pi="${i}"]`);const tab=previewTabs[i];if(!pane||!tab)return;pane.innerHTML='<div class="preview-loading muted">正在从 Notion 拉取数据…</div>';try{const v=await api(`/api/notion/preview-table?key=${encodeURIComponent(tab.key)}${force?'&refresh=1':''}`);previewData[i]=v;pane.innerHTML=previewTableHtml(v,i);bindPreviewEditing(pane,i);const rb=pane.querySelector('.preview-refresh');if(rb)rb.onclick=()=>loadPreviewTable(i,true)}catch(e){pane.innerHTML=`<div class="preview-error">⚠ ${esc(e.message||'加载失败')}<br><a href="${esc(tab.url||'')}" target="_blank" rel="noreferrer">在 Notion 中打开 ↗</a></div>`}}
function previewTableHtml(v,i){const cols=v.columns||[];const widths=cols.map(c=>`<col style="width:${Math.min(480,Math.max(96,c.width||180))}px">`).join('');const head=cols.map(c=>`<th>${esc(c.name)}</th>`).join('');const body=(v.rows||[]).map(r=>`<tr data-row="${esc(r._row_id||'')}">${cols.map(c=>`<td data-col="${esc(c.name)}" data-column-key="${esc(c.key)}">${r[c.key]||''}</td>`).join('')}</tr>`).join('');const incomplete=v.incomplete?'<span class="preview-incomplete" title="匿名接口行数受限，部分行可能未显示">⚠ 可能不全</span> ':'';return `<div class="preview-meta muted">${incomplete}${esc(v.title||'')} · ${(v.rows||[]).length} 行 · ${fmtDate(v.fetched_at)} · 双击可编辑，核对后确认写回</div><div class="preview-scroll"><table class="preview-table">${widths}<thead><tr>${head}</tr></thead><tbody>${body||`<tr><td colspan="${cols.length||1}" class="muted">空表</td></tr>`}</tbody></table></div><div class="preview-meta muted"><button class="preview-refresh">刷新</button></div>`}
function bindPreviewEditing(pane,i){if(!pane||!previewTabs[i])return;pane.querySelectorAll('.preview-table tbody td').forEach(td=>{td.ondblclick=()=>startCellEdit(td,i)})}
function previewCellText(fragment){
  const template=document.createElement('template');
  template.innerHTML=fragment;
  return template.content.textContent;
}
function startCellEdit(td,i){
  const tab=previewTabs[i],table=previewData[i],rowId=td.closest('tr')?.dataset.row;
  const col=table?.columns.find(c=>c.key===td.dataset.columnKey);
  const row=table?.rows.find(r=>r._row_id===rowId);
  if(!tab||!col||!rowId||!row||td.querySelector('.cell-editor'))return;
  const old=row[col.key],originalText=previewCellText(old),session=csrf;
  const input=document.createElement('textarea');
  input.value=originalText;
  input.className='cell-editor';
  td.replaceChildren(input);
  input.focus();input.select();
  let done=false;
  const current=()=>td.isConnected&&previewData[i]===table&&previewActive===i&&session===csrf&&
    $('#view-notion').classList.contains('active');
  const finish=async commit=>{
    if(done)return;
    done=true;
    const value=input.value;
    td.innerHTML=old;
    if(!commit||!current()||value===originalText)return;
    const change={key:tab.key,row_id:rowId,column_key:col.key,column:col.name,column_type:col.type,old,value};
    td.textContent='正在核对…';
    td.ondblclick=null;
    try{
      const plan=await api('/api/notion/preview-edit-plan',{method:'POST',body:JSON.stringify(change)},false);
      if(!current()||!plan.ticket)return;
      const message=['确认写回 Notion？',plan.table+' · '+plan.column,'行 '+plan.row_id,
        '原值 '+JSON.stringify(previewCellText(plan.old)),'新值 '+JSON.stringify(plan.value),
        '实际写入 '+JSON.stringify(plan.proposed)].join('\n');
      if(!confirm(message)||!current())return;
      td.textContent='保存中…';
      await api('/api/notion/preview-edit',{method:'POST',body:JSON.stringify({...change,ticket:plan.ticket,confirm:true})},false);
      toast('已写回 Notion：'+col.name);
      if(current())await loadPreviewTable(i,true);
    }catch(e){toast(e.message,true)}
    finally{
      if(td.isConnected){td.innerHTML=old;td.ondblclick=()=>startCellEdit(td,i)}
    }
  };
  input.onkeydown=e=>{
    if(e.isComposing||e.keyCode===229)return;
    if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();finish(true)}
    if(e.key==='Escape')finish(false);
  };
  input.onblur=()=>finish(true);
}
/* ============================== 链上交易检索 ============================== */
let chainPreview={mode:null,only:[]};
const CHAIN_DIRECTION_NAMES={out:'提款',in:'存款'};
function chainRowHtml(row,extra=''){return `<div class="chain-row"><strong>${esc(row.tx_hash||'')}</strong><br><span class="muted">${esc(row.date||'—')} · ${esc(row.type||'')} · ${esc(row.amount||'')}${row.direction?` · ${esc(CHAIN_DIRECTION_NAMES[row.direction]||row.direction)}`:''}</span>${row.purpose?`<br><span>${esc(row.purpose)}</span>`:''}${extra}</div>`}
async function scanChainMain(){const b=$('#scanChainMain'),st=$('#chainScanStatus'),box=$('#chainPreview');try{b.disabled=true;b.textContent='正在拉取链上交易…';st.textContent='主钱包全量检索中，可能需要几分钟';box.replaceChildren();const v=await api('/api/chain/scan-main');if(v.notice)toast(v.notice);chainPreview={mode:'main',ticket:v.ticket,only:(v.missing||[]).map(r=>r.tx_hash)};const rows=[...(v.missing||[]).map(r=>chainRowHtml(r)),...(v.mismatched||[]).map(r=>chainRowHtml(r,`<br><span class="muted">已有记录与链上推导不同（仅提示，绝不覆盖）：${esc(Object.entries(r.diffs||{}).map(([k,d])=>`${k} ${d.actual||'空'} ↔ ${d.expected}`).join('；'))}</span>`)),...(v.extra||[]).map(r=>`<div class="chain-row"><strong>${esc(r.tx_hash||'')}</strong><br><span class="muted">历史或手填记录（当前链上索引未返回；自动保留，绝不删除）</span></div>`)];box.innerHTML=`<div class="chain-summary"><span>数据时间 ${esc(fmtDate(v.updated_at))}</span><span>已扫描 ${v.scanned??0} 笔</span><span>将新增 <strong>${(v.missing||[]).length}</strong> 行</span><span>差异但保留 <strong>${(v.mismatched||[]).length}</strong> 行</span><span>历史/手填保留 <strong>${(v.extra||[]).length}</strong> 行</span><span class="flex-spacer"></span><button id="applyChainMain" class="primary" ${v.ticket&&chainPreview.only.length?'':'disabled'}>确认新增（不修改已有行）</button></div>`+(rows.join('')||empty('链上与表单一致，没有差异'));const apply=$('#applyChainMain');if(apply)apply.onclick=applyChainMain;st.textContent='预览完成，确认后只新增已核对的交易，保留已有记录'}catch(e){st.textContent='';toast(e.message,true)}finally{b.disabled=false;b.textContent='检索主钱包交易'}}
async function applyChainMain(){const b=$('#applyChainMain');if(!chainPreview.only.length)return toast('没有需要新增的交易',true);try{b.disabled=true;b.textContent='正在新增…';const v=await api('/api/chain/apply-main',{method:'POST',body:JSON.stringify({only:chainPreview.only,ticket:chainPreview.ticket,confirm:true})});await loadNotionOverview();toast(`写入完成\n新增 ${(v.created||[]).length} 行：${(v.created||[]).join(', ')||'无'}\n已有记录保持原样 ${(v.preserved||[]).length} 行\n跳过 ${(v.skipped||[]).length} 行\n失败 ${(v.errors||[]).length} 行${(v.errors||[]).length?'\n'+v.errors.map(x=>`${x.tx_hash}: ${x.error}`).join('\n'):''}`,(v.errors||[]).length>0);$('#chainPreview').replaceChildren()}catch(e){toast(e.message,true)}finally{b.disabled=false;b.textContent='确认新增（不修改已有行）'}}
async function scanChainMultisig(){const b=$('#scanChainMultisig'),st=$('#chainScanStatus'),box=$('#chainPreview');try{b.disabled=true;b.textContent='正在拉取多签交易…';st.textContent='检索各项目多签钱包中，可能需要几分钟';box.replaceChildren();const v=await api('/api/chain/scan-multisig');if(v.notice)toast(v.notice);const items=v.multisig||[];chainPreview={mode:'multisig',ticket:v.ticket,only:items.flatMap(m=>(m.rows||[]).map(r=>r.tx_hash))};let totalRows=0,totalExisting=0;const sections=items.map(m=>{totalRows+=(m.rows||[]).length;totalExisting+=m.existing||0;return `<div class="chain-row"><strong>${esc(m.project||m.multisig)}</strong><br><span class="muted">${esc(m.multisig||'')} · 已有 ${m.existing||0} 行</span>${m.source?'':'<br><span class="muted">⚠ 项目页缺少「资金使用情况」内联库</span>'}${(m.rows||[]).map(r=>chainRowHtml(r)).join('')}</div>`});box.innerHTML=`<div class="chain-summary"><span>数据时间 ${esc(fmtDate(v.updated_at))}</span><span>已知项目多签 <strong>${items.length}</strong> 个</span><span>将新增 <strong>${totalRows}</strong> 行</span><span>内联库已有 ${totalExisting} 行</span><span class="flex-spacer"></span><button id="applyChainMultisig" class="primary" ${v.ticket&&totalRows?'':'disabled'}>确认写入</button></div>`+(sections.join('')||empty('没有发现符合条件的项目多签或缺失交易'));const apply=$('#applyChainMultisig');if(apply)apply.onclick=applyChainMultisig;st.textContent='预览完成，请核对后再确认写入'}catch(e){st.textContent='';toast(e.message,true)}finally{b.disabled=false;b.textContent='检索多签钱包交易'}}
async function applyChainMultisig(){const b=$('#applyChainMultisig');try{b.disabled=true;b.textContent='正在写入…';const v=await api('/api/chain/apply-multisig',{method:'POST',body:JSON.stringify({ticket:chainPreview.ticket,confirm:true})});toast(`写入完成：新增 ${(v.written||[]).length} 行${(v.errors||[]).length?`\n失败 ${v.errors.length} 行：${v.errors.map(x=>`${x.multisig||''} ${x.tx_hash||''}: ${x.error}`).join('\n')}`:''}`,(v.errors||[]).length>0);$('#chainPreview').replaceChildren()}catch(e){toast(e.message,true)}finally{b.disabled=false;b.textContent='确认写入'}}

// 「显示上次结果」：只读服务端扫描缓存渲染到预览区，不触发链上检索，也不提供写入按钮
function chainCacheNote(updatedAt,count){return `<div class="chain-summary"><span>缓存数据时间 ${esc(fmtDate(updatedAt))}</span><span>共 <strong>${count}</strong> 条</span><span class="muted">（上次检索结果，只读显示；点「检索」按钮可续查更新）</span></div>`}
async function showChainMainCache(){const st=$('#chainScanStatus'),box=$('#chainPreview');st.textContent='读取本地缓存…';try{const v=await api('/api/chain/scan-main?cached=1');if(!v.cached){box.innerHTML=empty('还没有缓存的扫描结果，请先点「检索主钱包交易」');st.textContent='';return}
chainPreview={mode:null,only:[]};
const rows=[...(v.missing||[]).map(r=>chainRowHtml(r)),...(v.mismatched||[]).map(r=>chainRowHtml(r,`<br><span class="muted">不一致：${esc(Object.entries(r.diffs||{}).map(([k,d])=>`${k} ${d.actual||'空'}→${d.expected}`).join('；'))}</span>`)),...(v.extra||[]).map(r=>`<div class="chain-row"><strong>${esc(r.tx_hash||'')}</strong><br><span class="muted">表内多余（链上未找到，留待人工判断，不会自动删除）</span></div>`)];
box.innerHTML=chainCacheNote(v.updated_at,(v.missing||[]).length+(v.mismatched||[]).length+(v.extra||[]).length)+(rows.join('')||empty('缓存结果为空'));st.textContent='已显示上次主钱包扫描缓存'}catch(e){st.textContent='';toast(e.message,true)}}
async function showChainMultisigCache(){const st=$('#chainScanStatus'),box=$('#chainPreview');st.textContent='读取本地缓存…';try{const v=await api('/api/chain/scan-multisig?cached=1');const items=v.multisig||[];if(!v.cached){box.innerHTML=empty('还没有缓存的多签扫描结果，请先点「检索多签钱包交易」');st.textContent='';return}
chainPreview={mode:null,only:[]};let totalRows=0,totalExisting=0;
const sections=items.map(m=>{totalRows+=(m.rows||[]).length;totalExisting+=m.existing||0;return `<div class="chain-row"><strong>${esc(m.project||m.multisig)}</strong><br><span class="muted">${esc(m.multisig||'')} · 已有 ${m.existing||0} 行</span>${(m.rows||[]).map(r=>chainRowHtml(r)).join('')}</div>`});
box.innerHTML=chainCacheNote(v.updated_at,totalRows)+`<div class="chain-summary"><span>已知项目多签 <strong>${items.length}</strong> 个</span><span>内联库已有 ${totalExisting} 行</span></div>`+(sections.join('')||empty('缓存结果为空'));st.textContent='已显示上次多签扫描缓存'}catch(e){st.textContent='';toast(e.message,true)}}

function renderBackup(){
  const box=$("#dailyBackup"), label=$("#dailyBackupStatus"), b=state.business_backup;
  if(!box || !label)return;
  box.disabled=!b;
  box.checked=!!b?.enabled;
  label.textContent=(b?.last_day?'最近备份 '+b.last_day+' · '+b.last_file:(b?.enabled?'等待首次备份，重载后可查看结果':'尚无自动备份'))+
    (b?.error?' · 最近一次失败（'+b.error+'），请检查磁盘、备份目录和文件完整性。':'');
}
function renderSettings(){renderBackup();$("#dataExportPanel").hidden=!["operator","approver","administrator"].includes(state.session?.role);$("#settingTeamMode").checked=!!state.config?.team_mode;$("#systemFacts").innerHTML=`<div><span>程序版本</span><strong>${esc(state.config.version||'未知')}</strong></div><div><span>服务地址</span><strong>${esc(location.host)}</strong></div><div><span>页面关闭</span><strong>自动释放端口</strong></div><div><span>团队模式</span><strong>${state.config.team_mode?'已开启':'关闭'}</strong></div>${state.config.notion_enabled===false?'':`<div><span>Notion Token</span><strong>${state.config.notion_configured?'已配置':'未配置'}</strong></div><div><span>Notion 写入</span><strong>逐项确认</strong></div>`}<div><span>${state.config.team_mode?'共用 AI Key':'AI Key'}</span><strong>${state.ai?.has_key?'已配置':'未配置'}</strong></div>`}
async function loadForumSettings(){try{state.forum_settings=await api('/api/settings/forum');renderForumSettings()}catch(e){/* 旧版本服务端或无权限时静默 */}}
function renderForumSettings(){const v=state.forum_settings||{},team=state.config?.team_mode,input=$("#settingTalkUsername");if(input&&document.activeElement!==input){input.value=(team?state.session?.forum_username:v.talk_username)||'';input.disabled=!!team}const hint=$("#forumSettingsHint");if(hint)hint.textContent=(team?'团队身份由管理员配置；':'')+'草稿发布后可用回帖链接归档。'}
async function loadAudit(){try{const v=await api('/api/audit');$("#auditRows").innerHTML=(v.events||[]).map(x=>`<tr><td>${esc(fmtDate(x.created_at))}</td><td>${esc(x.actor)}</td><td>${esc(x.action)}</td><td>${esc(x.target)}</td><td><small>${esc(x.details_json)}</small></td></tr>`).join('')||`<tr><td colspan="5">${empty('暂无审计记录')}</td></tr>`}catch(e){toast(e.message,true)}}

/* ============================== 事件绑定 ============================== */
const withErrorToast=action=>()=>action().catch(error=>toast(error.message,true));
const compactNav=matchMedia('(max-width:740px)');
const accountTools=$('#accountTools');
accountTools.open=!compactNav.matches;
compactNav.addEventListener('change',()=>{accountTools.open=!compactNav.matches});
$$('#nav .workspace-link').forEach(item=>item.onclick=()=>{
  const section=item.dataset.section;
  // Re-selecting a section must not move an editor. Desk always returns to the inbox.
  if(section==='funds'&&item.classList.contains('active'))return globalThis.SparkFunds?.updateReminders?.();
  if(section!=='desk'&&item.classList.contains('active'))return;
  const tabs=$$('#sectionNav .nav-item').filter(tab=>tab.dataset.group===section&&visibleTab(tab));
  let target=tabs[0];
  if(section==='reply'){
    if(tabs.some(t=>t.dataset.view==='review')&&(!$('#reviewNavBadge').hidden||$('#reviewDueBadge'))){
      return openReviewQueue({fromReminder:true});
    }
    if(lastReplyTab&&sameSessionIdentity(lastReplyTab.session,state?.session)){
      target=tabs.find(tab=>tab.dataset.view===lastReplyTab.name)||target;
    }
  }
  // The existing tab handlers also dispatch calendar and review hooks.
  if(target&&!target.classList.contains('active'))target.click();
});
$$('.nav-item').forEach(x=>x.onclick=()=>x.dataset.view==='review'?openReviewQueue():switchView(x.dataset.view));
$$('[data-jump]').forEach(x=>x.onclick=()=>switchView(x.dataset.jump));
$("#refresh").onclick=()=>window.ForumScan.run(false);
$("#taskSearch").oninput=renderTasks;$("#taskFilter").onchange=renderTasks;$("#addTask").onclick=()=>openTask();$("#saveTask").onclick=()=>saveTask().catch(e=>toast(e.message,true));
$("#selectAllTasks").onchange=e=>{const rows=$$("#taskRows .row-check");rows.forEach(x=>{x.checked=e.target.checked;if(e.target.checked)selectedTasks.add(Number(x.dataset.id));else selectedTasks.delete(Number(x.dataset.id))});updateTaskSelectionUI()};
$("#batchComplete").onclick=()=>batchTasks('complete');$("#batchDelete").onclick=()=>batchTasks('delete');$("#exportTasksMd").onclick=exportTasksMd;
$("#timelineSearch").oninput=renderTimeline;$("#timelineLimit").onchange=renderTimeline;$("#toggleRejectedTimeline").onclick=()=>{timelineRejectionsCollapsed=!timelineRejectionsCollapsed;renderTimeline()};$("#refreshTimelinePosts").onclick=refreshTimelinePosts;
$$('[data-timeline-tab]').forEach(x=>x.onclick=()=>switchTimelineTab(x.dataset.timelineTab));
$('#trackingSearch').oninput=renderProjectTracking;
$('#trackingStatus').onchange=$('#trackingDifference').onchange=renderProjectTracking;
const trackingFreeze=$('#trackingFreezeCol');
function applyTrackingFreeze(){
  const on=trackingFreeze.checked;
  $('#timelineTrackingPane .tracking-wrap').classList.toggle('tracking-freeze',on);
  try{localStorage.setItem('trackingFreezeCol',on?'1':'0')}catch{}
}
try{
  const saved=localStorage.getItem('trackingFreezeCol');
  if(saved!==null)trackingFreeze.checked=saved==='1';
}catch{}
trackingFreeze.onchange=applyTrackingFreeze;
applyTrackingFreeze();
$('#trackingRows').onclick=e=>{
  const button=e.target.closest('.tracking-open,.agreement-open,.funding-open');
  if(e.target.id==='trackingAddTopic')return refreshTrackingTopic(e.target.dataset.topic);
  if(!button||isGuest())return;
  const id=button.closest('tr').dataset.topic;
  const row=state.project_tracking.projects.find(r=>String(r.topic_id)===id);
  if(row&&button.classList.contains('funding-open'))return openFunding(row);
  if(row)openTrackingDetail(row,'',button.classList.contains('agreement-open'));
};
$('#previewTracking').onclick=previewTracking;
$('#exportTracking').onclick=exportTracking;
$('#refreshTracking').onclick=()=>{$('#trackingTools').close();refreshProjectTracking('active')};
$('#rebuildTrackingAll').onclick=()=>{$('#trackingTools').close();refreshProjectTracking('all')};
$('#syncTrackingFunding').onclick=()=>{$('#trackingTools').close();syncTrackingFunding()};
$('#confirmImportTracking').onclick=confirmImportTracking;
$('#importTrackingText').onclick=()=>$('#trackingTools').close();
$('#importTrackingZip').onclick=()=>$('#trackingZipFile').click();
$('#trackingTools').ondragover=e=>{
  if([...e.dataTransfer.items].some(item=>item.kind==='file')){e.preventDefault();e.dataTransfer.dropEffect=state.config?.notion_enabled===false?'none':'copy'}
};
$('#trackingTools').ondrop=e=>{e.preventDefault();importTrackingZip(e.dataTransfer.files[0])};
$('#trackingZipFile').onchange=e=>importTrackingZip(e.target.files[0]);
$("#trackingRows").onchange=e=>{const select=e.target.closest('.tracking-weekday');if(select)editTrackingWeekday(select)};
$("#timelineRows").onclick=e=>{const row=e.target.closest('.timeline-track-row');if(row&&!e.target.closest('a,button,input,select'))jumpToTracking(row.dataset.topic)};
document.addEventListener('click',e=>{const button=e.target.closest('.jump-tracking');if(button)jumpToTracking(button.dataset.topic)});
$("#saveTemplate").onclick=()=>saveTemplate().catch(e=>toast(e.message,true));$("#copyTemplate").onclick=()=>navigator.clipboard.writeText(copyTemplateText()).then(()=>toast('已复制'));
$('#templateKind').onchange=templateFields;$('#templateEndingLanguage').onchange=templateFields;
$("#newTemplate").onclick=newTemplate;$("#editTemplate").onclick=()=>{if(!currentTemplate)return;templateMode(true);$("#templateEditor label:not([hidden]) :is(input,textarea,select):not([disabled]):not([readonly])")?.focus()};$("#cancelTemplate").onclick=cancelTemplate;
$("#draftFromTemplate").onclick=()=>{if(!templateSelectable(state.templates?.[currentTemplate])||!switchView('draft'))return;$("#draftTemplate").value=currentTemplate;updateDraftAction();toast(`已选择模板「${templateLabel(currentTemplate)}」，填写帖子 URL 后生成`)};
$("#taskFromTemplate").onclick=async()=>{if(!currentTemplate)return toast('请先选择模板',true);const title=`使用【${templateLabel(currentTemplate)}】模板回帖/发帖`;try{await api('/api/tasks',{method:'POST',body:JSON.stringify({title,type:quickTaskType(title),project:'',deadline:'',note:'',link:''})});await load();toast(`已添加任务：${title}`)}catch(e){toast(e.message,true)}};
$("#draftTemplate").onchange=()=>{loadDraftCompletions();updateDraftAction()};
$("#generateDraft").onclick=()=>generateDraft();$("#copyDraft").onclick=()=>navigator.clipboard.writeText($("#draftOutput").value).then(()=>toast('已复制'));
$("#translateDraft").onclick=async()=>{
  const revision=draftTopicRevision,output=$('#draftOutput'),text=output.value,button=$('#translateDraft');
  if(!text.trim())return toast('没有可翻译内容',true);
  if(button.disabled)return;
  const turn=viewRevision,owner=state.session,url=$('#draftUrl').value;
  const current=()=>turn===viewRevision&&owner===state?.session&&url===$('#draftUrl').value&&
    revision===draftTopicRevision&&text===output.value;
  button.disabled=true;
  try{
    const v=await api('/api/ai/translate',{method:'POST',body:JSON.stringify({text})});
    if(!current())return;
    if(!v.content?.trim())throw Error('译文为空，原文已保留。');
    if(!globalThis.WritingReview)throw Error('请刷新工作台后预览译文。');
    await WritingReview.translate(output,text,v.content,current);
  }catch(e){if(current())toast(e.message,true)}
  finally{button.disabled=false}
};
function requirePasswordTransport(){
  if(location.protocol!=='https:'&&!['localhost','127.0.0.1','[::1]'].includes(location.hostname))
    throw new Error('请从本机或私有 HTTPS 入口访问，勿通过局域网 HTTP 输入访问密钥或 Talk 密码');
}
$("#draftProject").onchange=e=>setDraftTopic(e.target.value);
$("#draftUrl").onchange=e=>setDraftTopic(e.target.value);
$("#draftMeeting").onchange=()=>{if(meetingDraftBusy)return;loadDraftCompletions();updateDraftAction();meetingDraftPlan=null;meetingDraftProgressText='';$('#resolutionPreview').textContent='';renderMeetingDraftPlan()};
$("#loadResolution").onclick=loadMeetingDraftPlan;
$('#loadOpinionDraftPlan').onclick=loadOpinionDraftPlan;
$('#opinionDraftWeek').onchange=()=>{
  if(meetingDraftPlan?.kind!=='committee_opinions')return;
  meetingDraftPlan=null;meetingDraftProgressText='';renderMeetingDraftPlan();
};
$("#generateMeetingDrafts").onclick=generateSelectedMeetingDrafts;
$('#openMeetingReview')&&($('#openMeetingReview').onclick=openReviewQueue);
$("#refreshDraftPage").onclick=withErrorToast(async()=>{
  if(meetingDraftBusy)return;
  const plan=meetingDraftPlan;
  await load();
  if(meetingDraftBusy||meetingDraftPlan!==plan)return;
  meetingDraftPlan=null;meetingDraftProgressText='';$('#resolutionPreview').textContent='';
  renderMeetingDraftPlan();toast('起草页已刷新');
});
$$('[data-kbtab]').forEach(x=>x.onclick=()=>{$$('[data-kbtab]').forEach(y=>y.classList.toggle('active',x===y));$$('.kb-pane').forEach(y=>y.classList.toggle('active',y.id===`kb-${x.dataset.kbtab}`));if(x.dataset.kbtab==='chunks')ensureKbChunks()});
$("#kbTagFilter").onchange=renderKbChunks;
$("#saveKnowledge").onclick=async()=>{if(!currentKnowledge)return toast('请先选择知识文件',true);try{await api('/api/knowledge',{method:'POST',body:JSON.stringify({path:currentKnowledge,content:$("#knowledgeContent").value})});kbChunks=[];await ensureKbChunks();toast('知识文件已保存')}catch(e){toast(e.message,true)}};
$("#rebuildIndex").onclick=rebuildIndex;
$("#saveTone").onclick=withErrorToast(async()=>{
  await api('/api/tone',{method:'POST',body:JSON.stringify({value:$("#toneContent").value})});
  await load();toast('措辞知识已保存');
});
$("#generateTone").onclick=async()=>{const b=$("#generateTone");try{b.disabled=true;b.textContent='AI 分析中…';const v=await api('/api/tone/generate',{method:'POST',body:'{}'});$("#toneContent").value=v.content;await load();toast('措辞知识库已更新（已综合分析主帖与关联帖）')}catch(e){toast(e.message,true)}finally{b.disabled=false;b.textContent='🤖 AI 分析生成'}};
$("#saveCharacters").onclick=withErrorToast(async()=>{
  const v=structuredClone(state.characters||[]);
  $$('.character-enabled').forEach(x=>v[x.dataset.i].enabled=x.checked);
  $$('.character-content').forEach(x=>v[x.dataset.i].content=x.value);
  await api('/api/legacy/section',{method:'POST',body:JSON.stringify({section:'characters',value:v})});
  await load();toast('人物角色已保存');
});
$("#resetCharacters").onclick=async()=>{if(!confirm('确定重置人物角色为默认？当前修改将丢失。'))return;try{await api('/api/characters/reset',{method:'POST',body:'{}'});await load();toast('人物角色已重置为默认')}catch(e){toast(e.message,true)}};
$("#newMeeting").onclick=()=>openMeetingDialog(true);
$("#saveMeeting").onclick=async()=>{
  if(!canEditMinutes())return;
  const button=$('#saveMeeting'),editor=$('#meetingEditor');
  try{
    button.disabled=true;
    if(!currentMeeting)throw new Error('请先新建或选择会议');
    const create=String(currentMeeting).startsWith('async-');
    const data=meetingPayload();
    editor.inert=true;
    if(!create)data.revision=originalMeetingRevision();
    const saved=await api(create?'/api/meetings':'/api/meetings/'+currentMeeting+'/update',
      {method:'POST',body:JSON.stringify(data)});
    currentMeeting=saved.id;globalThis.SparkMinutes?.loaded();
    await load();toast('会议已保存');
  }catch(error){meetingError(error)}
  finally{button.disabled=false;editor.inert=false}
};
$("#deleteMeeting").onclick=async()=>{
  if(!canEditMinutes())return;
  if(!currentMeeting||!confirm(globalThis.SparkMinutes?.editing()?'确定删除这次会议并放弃未保存的修改？':'确定删除这次会议？'))return;
  try{
    const headers={'If-Match':JSON.stringify(originalMeetingRevision()||'')};
    await api(`/api/meetings/${currentMeeting}`,{method:'DELETE',headers});
    currentMeeting='';globalThis.SparkMinutes?.loaded();await load();
  }catch(error){meetingError(error)}
};
$("#addResolution").onclick=addResolutionRow;
$("#importMeetings").onclick=()=>{
  if(!canEditMinutes())return;
  if(globalThis.SparkMinutes?.editing())return toast('请先保存或放弃原纪要修改。',true);
  $('#meetingFile').sourceRevision=state.meetings_revision;
  $('#meetingFile').click();
};
$("#meetingFile").onchange=async e=>{
  try{
    const file=e.target.files[0],revision=e.target.sourceRevision;
    if(!file||!canEditMinutes())return;
    const value=JSON.parse(await file.text());
    if(!Array.isArray(value))throw new Error('JSON 顶层必须是会议数组');
    if(!confirm(`导入将用文件中的 ${value.length} 场会议替换全部原纪要。确定继续吗？`))return;
    await api('/api/legacy/section',{method:'POST',body:JSON.stringify({section:'meetings',value,revision})});
    await load();toast(`已导入 ${value.length} 场会议`);
  }catch(error){meetingError(error)}
  finally{e.target.value=''}
};
$("#exportMeetings").onclick=()=>{const blob=new Blob([JSON.stringify(state.meetings||[],null,2)],{type:'application/json'}),a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='spark-meetings.json';a.click();URL.revokeObjectURL(a.href)};
$("#importMeetingText").onclick=()=>openMeetingDialog();
$("#exportMeetingMd").onclick=exportMeetingMd;
$("#refreshResPosts").onclick=refreshResPosts;
$("#miRefresh").onclick=refreshMeetingItems;
let notionInputBaseline='';
function notionEdited(){const text=$("#payload")?.value||'';return !!text&&text!==notionInputBaseline}
let selectedNotionJob='', notionPlan=null, notionPlanGeneration=0;
function cancelNotionPlan(){
  notionPlanGeneration++;
  notionPlan=null;
  $("#notionJobPreview").hidden=true;
  $("#notionJobDiff").textContent='';
}
function selectNotionJob(key){
  cancelNotionPlan();
  selectedNotionJob=key;
  $("#notionSelection").textContent=key?'所选作业 · '+key:'手动输入 · 每次只确认一个项目或一份周报';
}
function notionPlanStillCurrent(plan){
  return plan.generation===notionPlanGeneration && plan.raw===$("#payload").value &&
    plan.workflow===$("#workflow").value && plan.selected===selectedNotionJob &&
    plan.csrf===csrf && $('#view-notion').classList.contains('active');
}
$("#payload").addEventListener("input",cancelNotionPlan);
$("#workflow").addEventListener("change",cancelNotionPlan);
$("#cancelNotionJob").onclick=cancelNotionPlan;
$("#clearNotionJob").onclick=()=>{
  if(notionEdited()&&!confirm('放弃未执行的修改并清空输入？'))return;
  selectNotionJob('');
  $("#payload").value=notionInputBaseline='';
  SparkEdits.sync();
};
$("#execute").onclick=async e=>{
  const button=e.currentTarget;
  cancelNotionPlan();
  const plan={raw:$("#payload").value,workflow:$("#workflow").value,selected:selectedNotionJob,
    csrf,generation:notionPlanGeneration};
  try{
    button.disabled=true;
    const v=await api('/api/notion/plan',{method:'POST',body:JSON.stringify({
      workflow:plan.workflow,selected:plan.selected,payload:JSON.parse(plan.raw)})});
    if(!notionPlanStillCurrent(plan))return;
    if(!v.ticket||v.workflow!==plan.workflow||v.selected!==plan.selected)throw Error('预览已失效，请重新核对');
    const show=x=>x===undefined?'（无）':JSON.stringify(x,null,2);
    const lines=['待执行字段 · 本地作业原值 → 核对后的值'];
    const fields=new Set([...Object.keys(v.original),...Object.keys(v.effective)]);
    for(const name of fields){
      const before=show(v.original[name]),after=show(v.effective[name]);
      lines.push(name+'  '+(before===after?'沿用 '+after:before+' → '+after));
    }
    lines.push('','Notion 目标、现有记录与待新增内容',show(v.targets));
    $("#notionJobTarget").textContent='仅此作业 · '+v.key;
    $("#notionJobScope").textContent=({
      'new-project':'核对资金分配、交易和进行中项目。可能新建页面、补齐空字段和项目识别列。',
      weekly:'核对周报来源、正文及调整记录，同一楼层已有相同内容时仅核验。',
      completion:'核对已完成项目、进行中项目和资金分配。可能补齐识别列、复制项目页内容并更新状态。'
    })[plan.workflow]+' 请核对下方字段和原始资料。确认有效期 10 分钟。';
    $("#notionJobDiff").textContent=lines.join('\n');
    notionPlan={...plan,ticket:v.ticket,payload:v.payload};
    $("#notionJobPreview").hidden=false;
    $("#notionJobPreview").scrollIntoView({block:'nearest'});
  }catch(err){toast(err.message,true)}finally{button.disabled=false}
};
$("#confirmNotionJob").onclick=async e=>{
  const button=e.currentTarget,plan=notionPlan;
  if(!plan||!notionPlanStillCurrent(plan))return toast('配置或输入已改变，请重新预览',true);
  const {workflow,ticket,payload,selected}=plan;
  button.disabled=true;cancelNotionPlan();
  try{
    const v=await api('/api/notion/'+workflow,{method:'POST',body:JSON.stringify({ticket,payload,selected,confirm:true})},false);
    if($("#payload").value===plan.raw&&selectedNotionJob===selected){notionInputBaseline=plan.raw;SparkEdits.sync()}
    toast(v);
    try{await load()}catch{toast('已执行，列表更新失败。请先重载核对，不要重复提交。',true)}
  }catch(err){toast(err.message,true)}finally{button.disabled=false}
};
$("#inspectNotion")?.addEventListener("click",async e=>{
  const b=e.currentTarget, panel=$("#notionDifferences");
  b.disabled=true;
  try{
    const v=await api('/api/notion/inspect',{method:'POST',body:'{}'});
    state.notion_overview=v;
    renderNotionSources();
    const table=k=>NOTION_SOURCE_NAMES[k]||k;
    const row=r=>table(r.source)+' #'+r.topic_id+' · '+(r.field||'匹配到多行')+(r.expected?' → '+r.expected:'');
    const lines=[
      ...Object.entries(v.missing_columns).map(([k,fields])=>table(k)+' 缺少列 '+fields.join('、')),
      ...v.conflicts.map(r=>'需核对 '+row(r)),...v.missing_values.map(r=>'待补 '+row(r))
    ];
    panel.hidden=false;
    panel.querySelector('summary').textContent='只读检查完成，发现 '+lines.length+' 项待核对，未修改 Notion 或本地任务';
    panel.querySelector('div').textContent=lines.join('\n');
    panel.open=lines.length>0;
  }catch(err){toast(err.message,true)}finally{b.disabled=false}
});
$("#reconcileNotion").onclick=async()=>{const overview=state.notion_overview;
if(!overview?.inspect_only||!overview.ticket||$("#notionDifferences").hidden)return toast('请先点击「只读检查」核对差异。',true);
if(overview.conflicts?.length)return toast("请先核实项目身份冲突再重新检查。",true);
if(!confirm("确认本次对账？将按检查结果在 Notion 补建字段、补填项目编号和链接，并回读核对本地作业。不会执行待同步作业。"))return;
const ticket=overview.ticket;delete overview.ticket;const b=$("#reconcileNotion");try{b.disabled=true;b.textContent='正在检索四个表单…';const v=await api('/api/notion/reconcile',{method:'POST',body:JSON.stringify({confirm:true,ticket})},false);await load();state.notion_overview=v;renderNotionSources();const parts=Object.entries(v.sources||{}).map(([k,s])=>`${NOTION_SOURCE_NAMES[k]||k} ${s.count} 行`).join('，'),conflicts=v.conflicts||[];toast(`检索完成：${parts}${(v.verified_jobs||[]).length?`\n完整回读后核验作业 ${v.verified_jobs.length} 条`:''}${(v.matched_projects||[]).length?`\n回填稳定项目映射 ${v.matched_projects.length} 个`:''}${conflicts.length?`\n冲突 ${conflicts.length} 项：不会自动写入，请先人工合并`:''}`,conflicts.length>0)}catch(e){toast(e.message,true)}finally{b.disabled=false;b.textContent='对账并修补字段'}};
$("#scanChainMain").onclick=scanChainMain;$("#scanChainMultisig").onclick=scanChainMultisig;$("#showChainMainCache").onclick=showChainMainCache;$("#showChainMultisigCache").onclick=showChainMultisigCache;
{const ns=$("#notionSources");if(ns){ns.addEventListener('mouseover',e=>{const row=e.target.closest('.compact-row');if(row)locatePreviewRow(row)});ns.addEventListener('mouseout',e=>{if(!ns.contains(e.relatedTarget))clearRowHighlight()})}}
$("#dailyBackup")?.addEventListener("change",async e=>{
  const box=e.currentTarget;
  box.disabled=true;
  try{
    state.business_backup=await api('/api/data/daily-backup',{method:'POST',body:JSON.stringify({enabled:box.checked})});
    toast(state.business_backup.enabled?'已开启每日备份':'已停止每日备份，现有备份保留');
  }catch(error){toast(error.message,true)}
  finally{renderBackup()}
});
$("#exportAllData").onclick=async()=>{
  const button=$("#exportAllData"),status=$("#exportAllDataStatus");
  button.disabled=true;
  status.textContent="正在打包数据…";
  try{
    const response=await fetch('/api/data/export',{
      method:'POST',headers:{'X-CSRF-Token':csrf},cache:'no-store'
    });
    if(!response.ok){
      const result=await response.json().catch(()=>({}));
      throw new Error(result.error||`导出失败（HTTP ${response.status}）`);
    }
    const link=document.createElement('a');
    const url=URL.createObjectURL(await response.blob());
    link.href=url;
    link.download=response.headers.get('Content-Disposition')?.match(/filename="([^"]+)"/)?.[1]||'spark-workbench-data.zip';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url),60000);
    status.textContent="数据已打包，已开始下载。";
  }catch(error){status.textContent=error.message}
  finally{button.disabled=false}
};
function clearAIKeyInputs(){
  $('#settingKey').value='';
  $('#personalKey').value='';
}
window.addEventListener('pagehide',clearAIKeyInputs);
function aiSettingsForm(personal){
  const field=name=>$((personal?'#personal':'#setting')+name);
  return {
    personal,scope:personal?'personal':'shared',label:personal?'个人':'共用',
    allowed:(personal?state?.can_manage_personal_ai:state?.can_manage_ai_settings)===true,
    saved:(personal?state?.personal_ai:state?.ai)||{},
    provider:field('Provider'),model:field('Model'),key:field('Key'),
    endpoint:field('Endpoint'),url:field('BaseUrl'),
    test:field('Test'),status:field('TestStatus'),
    save:$(personal?'#savePersonalAI':'#saveSettings')
  };
}
function sameAIEndpoint(form){
  return form.saved.provider===form.provider.value&&(form.saved.base_url||'')===form.url.value.trim();
}
function savedAISelected(form){
  return sameAIEndpoint(form)&&form.saved.model===form.model.value.trim()&&!form.key.value&&
    (!form.personal||form.saved.enabled===$('#personalEnabled').checked);
}
function updateAIConnection(form){
  const {personal,allowed,saved,key,test,status}=form;
  const reusable=saved.has_key&&sameAIEndpoint(form);
  key.placeholder=personal?(reusable?'已保存，留空保留个人 Key':'请输入自己的 API Key'):
    (!reusable&&!form.endpoint.hidden?'更换地址或协议须填写对应的共用 Key':'留空保留该服务商已有的 Key');
  test.hidden=status.hidden=!allowed||!hasAIProviders();
  const ready=saved.has_key&&!saved.unavailable&&(!personal||saved.enabled)&&savedAISelected(form);
  test.disabled=test.hidden||!ready||!!test.dataset.busy||form.save.disabled;
  status.classList.remove('aiError');
  status.textContent=test.hidden?'':!ready?(personal?'请先启用并保存个人配置，再测试连接。':'请先保存共用配置，再测试连接。'):
    test.dataset.busy?'正在测试连接…':'仅用已保存配置发送固定短句，不含项目材料，可能产生费用。';
}
function setAIModelChoices(form){
  const {personal,saved,provider,key,endpoint,url,model}=form;
  const item=aiProvider(provider.value),models=item?.models||[];
  const same=saved.provider===provider.value;
  key.value='';
  endpoint.hidden=!form.allowed||!item?.custom;
  url.value=item?.custom&&same?saved.base_url||'':'';
  url.disabled=endpoint.hidden;
  $(personal?'#personalModels':'#sharedModels').replaceChildren(...models.map(name=>new Option(name,name)));
  const preferred=same?saved.model:!item?.custom&&state.ai?.provider===provider.value?state.ai.model:'';
  model.value=preferred||models[0]||'';
  updateAIConnection(form);
}
function renderAISettingsAccess(){
  const team=state.config.team_mode,allowed=state.can_manage_ai_settings===true;
  $('#aiSettingsTitle').textContent=team?'共用 AI 服务':'AI 服务';
  $('#saveSettings').textContent=team?'保存共用设置':'保存 AI 设置';
  $('#aiSettingsWrite').hidden=!allowed;
  $('#aiSettingsHint').textContent=allowed
    ?(team?'联络员和三位表决委员都可修改。保存后影响使用共用配置的成员和后台自动任务。':'')
    :'当前账号无权修改共用 AI 设置。';
  const own=state.can_manage_personal_ai===true,personal=own?state.personal_ai:null;
  $('#personalAISettings').hidden=!own;
  $('#personalEnabled').disabled=!own;
  $('#personalEnabled').checked=!!personal?.enabled;
  $('#clearPersonalAI').disabled=!personal?.has_key&&!personal?.unavailable;
  for(const form of [aiSettingsForm(false),aiSettingsForm(true)]){
    for(const field of [form.provider,form.model,form.key,form.save])field.disabled=!form.allowed;
    const catalog=aiProviders();
    form.provider.replaceChildren(...catalog.map(item=>new Option(item.label,item.id)));
    const preferred=form.saved.provider||state.ai?.provider||'siliconflow';
    form.provider.value=aiProvider(preferred)?preferred:catalog[0].id;
    setAIModelChoices(form);
  }
  $('#effectiveAIStatus').textContent='';
  if(isGuest()){
    $('#draftModel').replaceChildren();
    delete $('#draftModel').dataset.aiDefault;
    $('#draftAIScope').textContent='';
    $('#weeklyAIStatus').textContent='';
  }
  if(!own)return;
  const ai=effectiveAI(),status=$('#effectiveAIStatus');
  status.classList.toggle('aiError',!!ai.unavailable);
  status.textContent=ai.unavailable&&ai.scope==='personal'?
    '个人配置无法读取，AI 调用已暂停。请重新填写并保存，或清除个人设置以使用共用配置。':
    '当前使用'+aiSummary(ai);
}
async function testAIConnection(form){
  const {test,status,scope,label,saved}=form;
  if(!form.allowed||test.disabled||!savedAISelected(form))return;
  if(!confirm('测试已保存的'+aiLabel({...saved,scope})+' · '+saved.model+
      '？仅发送固定短句，不含项目材料，可能产生费用。'))return;
  const current=captureReadSession();
  test.dataset.busy='1';
  updateAIConnection(form);
  let result,failed=false;
  try{
    const reply=await api('/api/ai/test-connection',{method:'POST',body:JSON.stringify({scope})},false);
    if(!reply.ok||reply.provider!==saved.provider||reply.model!==saved.model||reply.scope!==scope)
      throw new Error('测试结果与当前配置不符，请刷新后核对。');
    result=label+'连接成功 · '+reply.model+' · '+reply.elapsed_ms+' 毫秒';
  }catch(error){failed=true;result=error.message}
  finally{
    delete test.dataset.busy;
    updateAIConnection(aiSettingsForm(form.personal));
    if(current()&&savedAISelected(form)){
      status.classList.toggle('aiError',failed);
      status.textContent=result;
    }
  }
}
function aiSavePayload(form){
  const {personal,saved,label}=form;
  const provider=form.provider.value,model=form.model.value.trim(),api_key=form.key.value.trim();
  const item=aiProvider(provider),data={provider,model,api_key};
  if(personal){
    data.enabled=$('#personalEnabled').checked;
    if(!data.enabled&&saved.enabled&&saved.has_key){
      if((api_key||!sameAIEndpoint(form)||model!==saved.model)&&
          !confirm('停用后将恢复共用配置。本次输入不会保存，仍保留之前的个人设置。继续停用？'))return;
      return {provider:saved.provider,model:saved.model,enabled:false,api_key:'',
        ...(saved.base_url?{base_url:saved.base_url}:{})};
    }
  }
  if(!item||!model)throw new Error('请先选择服务商并填写模型 ID。');
  if(item.custom){
    data.base_url=form.url.value.trim();
    let url;
    try{url=new URL(data.base_url)}catch{}
    if(!url||url.protocol!=='https:'||url.port||url.username||url.password||/[?#]/.test(data.base_url))
      throw new Error('请填写可信的公网 HTTPS 根地址，不含凭证、查询参数或片段。');
  }
  if(!api_key&&(personal||item.custom)&&(!sameAIEndpoint(form)||!saved.has_key))
    throw new Error('首次配置或更换服务商、协议、地址时须填写对应的'+label+' API Key。');
  if(item.custom&&!confirm('确认将'+label+' AI 服务设为 '+item.label+' · '+data.base_url+
      '？该服务会收到密钥及 AI 处理的内部材料。'+(personal?'':'此设置影响使用共用配置的成员和后台任务。')))return;
  return data;
}
async function saveAISettings(form,clear=false){
  const {personal,save,key}=form;
  if(!form.allowed||save.disabled)return;
  if(clear&&!confirm('确定清除我的个人模型和密钥并恢复使用共用配置？'))return;
  let data;
  try{data=clear?{clear:true}:aiSavePayload(form)}
  catch(error){toast(error.message,true);return}
  if(!data)return;
  key.value='';
  save.disabled=true;
  if(personal)$('#clearPersonalAI').disabled=true;
  updateAIConnection(form);
  try{
    await api(personal?'/api/settings/ai/personal':'/api/settings/ai',{method:'POST',body:JSON.stringify(data)});
    await load();
    toast(clear?'个人 AI 设置已清除':personal?'个人 AI 设置已保存':'AI 设置已保存');
  }catch(e){toast(e.message,true)}
  finally{
    const fresh=aiSettingsForm(personal);
    save.disabled=!fresh.allowed;
    if(personal)$('#clearPersonalAI').disabled=!fresh.allowed||(!fresh.saved.has_key&&!fresh.saved.unavailable);
    updateAIConnection(fresh);
  }
}
for(const personal of [false,true]){
  const form=aiSettingsForm(personal);
  const update=()=>updateAIConnection(aiSettingsForm(personal));
  form.provider.onchange=()=>setAIModelChoices(aiSettingsForm(personal));
  form.url.oninput=()=>{form.key.value='';update()};
  form.model.oninput=form.key.oninput=update;
  if(personal)$('#personalEnabled').onchange=update;
  form.test.onclick=()=>testAIConnection(aiSettingsForm(personal));
  form.save.onclick=()=>saveAISettings(aiSettingsForm(personal));
}
$('#clearPersonalAI').onclick=()=>saveAISettings(aiSettingsForm(true),true);
$("#saveLocalSettings").onclick=async()=>{try{const v=await api('/api/settings/local',{method:'POST',body:JSON.stringify({team_mode:$("#settingTeamMode").checked})});await load();$("#localSettingsHint").textContent=v.restart_required?'团队模式已保存，重启本地服务后生效':'设置已保存';toast('开关已保存'+(v.restart_required?'（团队模式需重启服务生效）':''))}catch(e){toast(e.message,true)}};
$("#saveForumSettings").onclick=async()=>{try{if(state.config?.team_mode)throw new Error('团队模式请联系管理员绑定论坛账号');const username=$("#settingTalkUsername").value.trim();if(!username)throw new Error('请填写 Talk 用户名');await api('/api/settings/forum',{method:'POST',body:JSON.stringify({talk_username:username})});await load();toast('Talk 用户名已保存')}catch(e){toast(e.message,true)}};
document.addEventListener('click',async e=>{
  const b=e.target.closest('.use-draft');
  if(b&&switchView('draft'))setDraftTopic(b.dataset.url);
  const action=e.target.closest('.dismiss-job,.load-job');
  if(!action)return;
  const job=(state.jobs||[]).find(x=>x.idempotency_key===action.dataset.key);
  if(!job)return toast('作业已变化，请重载工作台。',true);
  if(action.classList.contains('dismiss-job')){
    const message=job.workflow==='weekly'?
      '确认跳过项目 #'+job.topic_id+' 的第 '+job.payload?.post_number+' 楼？该作业不会写入 Notion，后续周报可继续核验。':
      '确定忽略该同步作业？将不再显示。';
    if(!confirm(message))return;
    action.disabled=true;
    try{
      await api('/api/jobs/dismiss',{method:'POST',body:JSON.stringify({key:job.idempotency_key})});
      await load();toast('已忽略');
    }catch(err){toast(err.message,true)}finally{action.disabled=false}
    return;
  }
  if(!job.payload||notionEdited()&&!confirm('已有未执行的修正，确认替换？')||!switchView('notion'))return;
  selectNotionJob(job.idempotency_key);
  $("#workflow").value=job.workflow.replace('-','_')==='in_progress'?'new-project':job.workflow==='weekly'?'weekly':'completion';
  $("#payload").value=notionInputBaseline=JSON.stringify(job.payload,null,2);
  SparkEdits.sync();
  $('#payload').scrollIntoView({block:'center'});toast('已载入作业，请核对原帖与内容后预览。');
});
$("#manualProject").onclick=async()=>{const url=prompt('输入 Nervos Talk 项目帖子 URL');if(!url)return;const bucket=prompt('输入分组：submitted / pending / in_progress / rejection / completion / closure','in_progress');if(!bucket)return;try{await api('/api/board/manual',{method:'POST',body:JSON.stringify({url,bucket})});await load();boardBucket=bucket;renderBoardTabs();renderBoard();toast('项目已加入看板并保存分组规则')}catch(e){toast(e.message,true)}};
$("#wlTarget").onchange=updateWlBar;$("#wlAdd").onclick=addWhitelist;
async function loadInitialWorkbench(loadFn=load,delayFn=ms=>new Promise(resolve=>setTimeout(resolve,ms)),setStatus=text=>{$("#connection").textContent=text}){
  const maxAttempts=3;
  for(let attempt=1;attempt<=maxAttempts;attempt++){
    try{await loadFn();return}
    catch(e){
      if(e.message==='已取消登录'){setStatus('等待登录');throw e}
      if(e.recoveryRequired){setStatus('数据需恢复');throw e}
      if(attempt===maxAttempts){setStatus('工作台加载失败，请刷新重试');throw e}
      setStatus(`工作台加载失败，正在重试（${attempt}/${maxAttempts-1}）…`);
      await delayFn(attempt*1000);
    }
  }
}
function initialLoadError(e){
  if(!e.recoveryRequired)return toast(`工作台加载失败：${e.message}，请刷新页面重试。`,true);
  const message=document.createElement('section');
  message.className='panel';
  message.setAttribute('role','alert');
  message.textContent=e.message;
  $('#view-overview').replaceChildren(message);
}
loadInitialWorkbench().then(loadNotionPreview).catch(initialLoadError);

/* ===== 草稿审阅队列：AI 起草自动入队，时间线/纪要页进入，左右对照连续审阅 ===== */
let pendingRevision=0, badgeRequest=0;
function updatePendingCount(n){
  pendingRevision++;
  const nb=$('#reviewNavBadge');
  nb.hidden=!n;nb.textContent='待审 '+(n>99?'99+':String(n));
  nb.setAttribute('aria-label','全部评审期待我审阅 '+n+' 份草稿');
}
function updateReviewBadge(n,due=0){
  badgeRequest++;
  if(n!=null)updatePendingCount(n);
  $('#reviewDueBadge')?.remove();
  if(due&&['operator','approver','administrator'].includes(state.session?.role)){
    const badge=document.createElement('small');
    badge.id='reviewDueBadge';badge.className='publish-due';
    badge.textContent='待发 '+due;badge.title='今日计划或已逾期的草稿，需人工发帖';
    $('#reviewNavBadge').after(badge);
  }
}
async function loadReviewBadge(){
  const request=++badgeRequest, revision=pendingRevision, current=captureReadSession();
  try{
    const v=await api('/api/drafts?status=pending');
    if(request!==badgeRequest||!current()||isGuest()||!Array.isArray(v.drafts))return;
    // A newer dashboard read can already have supplied the personal count.
    updateReviewBadge(revision===pendingRevision?v.drafts.length:null,v.publication_due);
  }catch(e){}
}
let reviewList=[],reviewIndex=0,reviewDocument=null,reviewTicket=0,reviewBusy=false,reviewSelection=null,reviewEditingCommentId=null;
let reviewQueueRequest=0,reviewOrphanedEdit=false;
let reviewQueueMode="pending",reviewQueues={pending:[],reviewed:[],published:[]},reviewWeek="*",reviewCategory="";
let reviewMode='draft',proposalRequested=false;
let reviewEditing=false,reviewAlignedText=null;
const reviewEditor=()=>$('#reviewDraft');
const reviewBackToTop=$('#reviewBackToTop');
window.addEventListener('scroll',()=>{reviewBackToTop.hidden=window.scrollY===0},{passive:true});
reviewBackToTop.onclick=()=>{
  $('#reviewPendingTab').focus({preventScroll:true});
  window.scrollTo({top:0,behavior:'instant'});
};

const reviewDirty=()=>reviewOrphanedEdit||!!reviewDocument&&reviewEditor().value!==reviewDocument.draft_content;
const reviewStatus=text=>{$('#reviewEditStatus').textContent=text};
window.reviewPhraseHost={api,esc,fmtDate,toast,reviewEditor:()=>{
  if(reviewEditor().disabled||reviewEditor().readOnly)return null;
  if(!reviewEditing)setReviewEditing(true);
  return reviewEditor();
},username:()=>state.session?.username||'local-admin'};
function reviewSelectedRange(){
  const editor=reviewEditor();
  if(reviewEditing)return [editor.selectionStart,editor.selectionEnd];
  const selection=window.getSelection();
  if(!selection?.rangeCount||selection.isCollapsed)return [0,0];
  const range=selection.getRangeAt(0);
  const endpoint=(node,offset)=>{
    const paragraph=(node.nodeType===Node.TEXT_NODE?node.parentElement:node)?.closest?.('.review-paragraph');
    if(!paragraph||!$('#reviewBasisContent').contains(paragraph))return null;
    const prefix=document.createRange();
    prefix.selectNodeContents(paragraph);prefix.setEnd(node,offset);
    return Number(paragraph.dataset.start)+prefix.toString().length;
  };
  const start=endpoint(range.startContainer,range.startOffset),end=endpoint(range.endContainer,range.endOffset);
  return start===null||end===null?[0,0]:[start,end];
}
function setReviewEditing(editing){
  const [start,end]=reviewSelectedRange();
  reviewEditing=editing;
  const editor=reviewEditor();
  editor.hidden=!editing;
  $('#reviewBasis').hidden=editing||!reviewDocument;
  $('#reviewEditMode').textContent=editing?'返回逐段对照':'编辑正文';
  if(editing){
    editor.focus();editor.setSelectionRange(start,end);
  }else if(reviewDocument){
    renderReviewBasis(reviewDocument);
  }
  reviewControls();
}
function reviewControls(){
  SparkEdits.sync();
  const active=!!reviewDocument&&!reviewBusy;
  const editable=active&&reviewQueueMode==='pending'&&reviewDocument.viewer_status==='pending';
  reviewEditor().disabled=!reviewDocument&&!reviewOrphanedEdit;
  reviewEditor().readOnly=!editable;
  const rewrite=$('#reviewApprovalRewrite');
  rewrite.hidden=!reviewDocument?.basis?.draft_context?.approval||reviewQueueMode==='published'||
    !!reviewDocument.published_post_id||!canManageRound();
  rewrite.disabled=!active;
  const submit=$('#reviewNewRound');
  submit.hidden=!reviewDocument||!canManageRound();
  submit.disabled=!active||reviewDirty();
  $('#reviewSave').disabled=!editable||!reviewDirty();
  $('#reviewMark').hidden=reviewQueueMode==='published';
  $('#reviewMark').disabled=!active;
  $('#reviewMark').textContent=reviewQueueMode==='pending'?'✓ 完成审阅并继续':'↩ 退回我的待审';
  const copyDraft=$('#reviewCopyDraft');
  copyDraft.hidden=reviewQueueMode!=='reviewed'||!reviewDocument?.draft_content?.trim();
  copyDraft.disabled=!active;
  const approval=$('#reviewApprove');
  $('#reviewApprovalControl').hidden=!reviewDocument||reviewQueueMode==='published';
  approval.disabled=!active||reviewDocument.viewer_status==='published';
  approval.checked=Boolean(reviewDocument?.my_approval);
  const [start,end]=reviewSelectedRange();
  $('#reviewCommentAdd').disabled=!editable||start===end;
  $('#reviewApplyOpen').disabled=!active;
  $('#reviewAddManual').disabled=reviewBusy;
  for(const button of $$('#reviewComments .review-comment-actions button,#reviewPeers button')){
    button.disabled=!active;
  }
  $('#reviewEditMode').disabled=!editable;
  $('#reviewPrev').disabled=reviewBusy||reviewIndex<=0;
  $('#reviewNext').disabled=reviewBusy||reviewIndex>=reviewList.length-1;
  $('#draftTrashOpen').hidden=!canManageDraftTrash();
  $('#draftTrashOpen').disabled=reviewBusy;
  const canDelete=canDeleteReviewDraft();
  $('#reviewDelete').hidden=!canDelete;
  $('#reviewDelete').disabled=!canDelete||reviewBusy;
  const canLink=reviewDocument&&['reviewed','published'].includes(reviewDocument.viewer_status)&&
    ['operator','approver','administrator'].includes(state.session?.role);
  const published=reviewDocument?.published_url;
  $('#reviewPublicationOpen').hidden=!canLink;
  $('#reviewPublicationOpen').disabled=!active;
  $('#reviewPublicationOpen').textContent=published?'编辑楼层关联':'标记为已发布';
  $('#reviewPublicationTitle').textContent=$('#reviewPublicationOpen').textContent;
  $('#reviewPublicationCancel').disabled=!active;
  $('#reviewPublicationUrl').disabled=!active;
  $('#reviewPublicationSubmit').disabled=!active;
  $('#reviewPublicationSubmit').textContent=published?'更新楼层关联':'标记为已发布';
  $('#reviewPublicationRevoke').hidden=!published;
  $('#reviewPublicationRevoke').disabled=!active;
}
function reviewDecisionText(review){
  if(!review)return '';
  if(review.decision==='approved')return '同意草稿';
  if(review.decision==='endorsed')return `附议 ${review.target_username||'其他成员'}`;
  if(review.decision==='expired')return '超期自动已阅';
  return '完成审阅';
}
const reviewCalendar=new Intl.DateTimeFormat('en',{
  timeZone:'Asia/Shanghai',year:'numeric',month:'numeric',day:'numeric'
});
function reviewWeekKey(value){
  const iso=String(value||'').trim().replace(' ','T');
  // Older drafts saved without a timezone also represent UTC, as in storage.py.
  const naive=/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/.test(iso);
  const parsed=new Date(naive?iso+'Z':iso);
  if(Number.isNaN(parsed.getTime()))return '';
  const {year,month,day}=Object.fromEntries(reviewCalendar.formatToParts(parsed)
    .map(part=>[part.type,part.value]));
  const start=new Date(Date.UTC(Number(year),Number(month)-1,Number(day)));
  start.setUTCDate(start.getUTCDate()-(start.getUTCDay()+4)%7);
  return start.toISOString().slice(0,10);
}
function reviewWeekLabel(key){
  const start=new Date(key+'T00:00:00Z');
  const end=new Date(start);
  end.setUTCDate(end.getUTCDate()+6);
  const dayLabel=date=>(date.getUTCMonth()+1)+'月'+date.getUTCDate()+'日';
  const endYear=end.getUTCFullYear()===start.getUTCFullYear()?'':end.getUTCFullYear()+'年';
  return start.getUTCFullYear()+'年'+dayLabel(start)+' 至 '+endYear+dayLabel(end);
}
function reviewWeeks(){
  const weeks=new Set([reviewWeekKey(new Date().toISOString())]);
  for(const queue of Object.values(reviewQueues))for(const draft of queue){
    const key=(draft.reply_week||reviewWeekKey(draft.created_at));if(key)weeks.add(key);
  }
  return [...weeks].filter(Boolean).sort().reverse();
}
function reviewWeekCount(mode){
  return (reviewQueues[mode]||[]).filter(d=>(reviewWeek==='*'||(d.reply_week||reviewWeekKey(d.created_at))===reviewWeek)&&
    (globalThis.SparkMeeting?.includesDraft?.(d)??true)&&
    (mode!=='published'||!$('#publishedWeek')?.value||d.published_week===$('#publishedWeek').value)).length;
}
function renderReviewWeekBar(weeks){
  const current=reviewWeekKey(new Date().toISOString()),select=$('#reviewWeek');
  select.replaceChildren(new Option('全部评审期','*'));
  for(const week of weeks){
    const option=document.createElement('option');
    option.value=week;option.textContent=reviewWeekLabel(week)+(week===current?'（本周）':'');
    select.append(option);
  }
  select.value=reviewWeek;
  const index=weeks.indexOf(reviewWeek);
  $('#reviewWeekPrev').disabled=index<0||index>=weeks.length-1;
  $('#reviewWeekNext').disabled=index<=0;
  const otherPending=reviewWeek==='*'?0:reviewQueues.pending.filter(d=>(d.reply_week||reviewWeekKey(d.created_at))!==reviewWeek).length;
  $('#reviewWeekInfo').textContent=otherPending>0?'其他周另有 '+otherPending+' 份待审':'';
  $('#publishedWeek').hidden=reviewQueueMode!=='published';
}
function applyReviewWeekFilter(){
  const weeks=reviewWeeks();
  if(!reviewWeek||reviewWeek!=='*'&&!weeks.includes(reviewWeek))reviewWeek='*';
  const drafts=(reviewQueues[reviewQueueMode]||[]).filter(d=>(reviewWeek==='*'||(d.reply_week||reviewWeekKey(d.created_at))===reviewWeek)&&
    (globalThis.SparkMeeting?.includesDraft?.(d)??true)&&
    (reviewQueueMode!=='published'||!$('#publishedWeek')?.value||d.published_week===$('#publishedWeek').value));
  const categories=Object.entries(REVIEW_TOPIC_BUCKET_LABELS);
  const order=new Map(categories.map(([key],index)=>[key,index]));
  const counts=new Map(categories.map(([key])=>[key,0]));
  for(const {topic_bucket:key} of drafts)if(counts.has(key))counts.set(key,counts.get(key)+1);
  if(reviewCategory&&!counts.get(reviewCategory))reviewCategory='';
  const select=$('#reviewCategory');
  select.replaceChildren(new Option('全部分类（'+drafts.length+'）',''),
    ...categories.map(([key,label])=>{
      const count=counts.get(key),option=new Option(label+'（'+count+'）',key);
      option.disabled=!count;
      return option;
    }));
  select.value=reviewCategory;
  reviewList=drafts.filter(d=>!reviewCategory||d.topic_bucket===reviewCategory)
    .sort((a,b)=>(order.get(a.topic_bucket)??order.size)-(order.get(b.topic_bucket)??order.size));
  $('#reviewPendingTab').textContent=`待审阅（${reviewWeekCount('pending')}）`;
  $('#reviewReviewedTab').textContent=`已审阅（${reviewWeekCount('reviewed')}）`;
  $('#reviewPublishedTab').textContent=`已发布（${reviewWeekCount('published')}）`;
  renderReviewWeekBar(weeks);
  return reviewList;
}
function stepReviewWeek(delta){
  const weeks=reviewWeeks(),index=weeks.indexOf(reviewWeek),next=index+delta;
  if(next<0||next>=weeks.length||!mayLeaveReview())return;
  reviewWeek=weeks[next];applyReviewWeekFilter();reviewIndex=0;showReviewItem();
}
function sameReviewItem(a,b){
  return !!a&&!!b&&a.id===b.id&&String(a.topic_id||'')===String(b.topic_id||'');
}
async function refreshReviewQueues({opening=false,advance=false}={}){
  const request=++reviewQueueRequest,ticket=reviewTicket,view=$('.view.active'),turn=viewRevision,currentSession=captureReadSession();
  const result=await api('/api/drafts?work=1');
  if(request!==reviewQueueRequest||ticket!==reviewTicket||!currentSession())return false;
  if(opening&&(turn!==viewRevision||view!==$('.view.active')||reviewBusy||reviewDirty()))return false;
  // Pending item reads, open editors and the floating project must refer to the same draft.
  const current=reviewDocument||reviewList[reviewIndex];
  reviewQueues={pending:[],reviewed:[],published:[]};
  for(const draft of result.drafts||[])reviewQueues[draft.viewer_status]?.push(draft);
  globalThis.SparkPublication?.render(result);
  applyReviewWeekFilter();
  updateReviewBadge(reviewQueues.pending.length,(result.drafts||[]).filter(d=>['今日计划','逾期'].includes(d.publish_due)).length);
  if(current&&!advance&&$('#view-review').classList.contains('active')){
    reviewIndex=reviewList.findIndex(row=>sameReviewItem(current,row));
    if(reviewIndex<0){
      await showReviewItem({missing:true});
    }else{
      $('#reviewCounter').textContent=`${reviewIndex+1} / ${reviewList.length}`;
      reviewControls();
    }
  }
  return true;
}
async function selectReviewQueue(mode,index=0,targetId=null,expectedRound=null){
  if(!mayLeaveReview())return;
  reviewQueueMode=mode;applyReviewWeekFilter();
  reviewIndex=targetId===null?index:reviewList.findIndex(d=>d.id===targetId);
  $$('[data-review-queue]').forEach(button=>button.classList.toggle('active',button.dataset.reviewQueue===mode));
  await showReviewItem({missing:reviewIndex<0,expectedRound});
  return reviewIndex>=0;
}
function renderReviewPeers(value){
  const box=$('#reviewPeers');box.replaceChildren();
  if(!value){box.hidden=true;return}
  box.hidden=false;
  if(value.my_review){
    const mine=document.createElement('span');mine.className='review-peer-mine';
    mine.textContent=`我的状态：${reviewDecisionText(value.my_review)} · ${fmtDate(value.my_review.reviewed_at)}`;box.append(mine);
  }
  for(const a of value.approvals||[]){
    const agreement=document.createElement('span');agreement.className='review-agreement';
    agreement.textContent=(a.username===state.session.username?'我':a.username)+' · 同意草稿 · '+fmtDate(a.approved_at);
    box.append(agreement);
  }
  const reviews=value.other_reviews||[];
  if(!reviews.length){
    const none=document.createElement('span');none.className='muted';none.textContent='暂无其他成员完成明确审阅。';box.append(none);
  }
  for(const review of reviews){
    const row=document.createElement('span');row.className='review-peer';
    const text=document.createElement('span');text.textContent=`${review.username} · ${reviewDecisionText(review)} · ${fmtDate(review.reviewed_at)}`;row.append(text);
    if(reviewQueueMode==='pending'){
      const endorse=document.createElement('button');endorse.type='button';endorse.textContent='附议';endorse.disabled=reviewBusy;
      endorse.onclick=()=>endorseReview(review.username);row.append(endorse);
    }
    box.append(row);
  }
}
function mayLeaveReview(){
  if(reviewBusy||$('#reviewCommentDialog').open||$('#reviewApplyDialog').open||
     $('#reviewSharedBasisDialog').open||$('#reviewPublicationDialog').open)return false;
  if(!reviewDirty())return true;
  if(!confirm('草稿还有未保存的修改。放弃修改并离开？'))return false;
  reviewOrphanedEdit=false;reviewEditor().value=reviewDocument?.draft_content||'';
  reviewControls();
  return true;
}
function selectReviewQuote(editor,start,end){
  editor.focus();
  editor.setSelectionRange(start,end);
  const mirror=document.createElement('div'),marker=document.createElement('span'),css=getComputedStyle(editor);
  mirror.className='review-quote-mirror';mirror.style.width=editor.clientWidth+'px';
  for(const prop of ['font','lineHeight','letterSpacing','padding','tabSize','wordBreak','overflowWrap']){
    mirror.style[prop]=css[prop];
  }
  const before=editor.value.slice(0,start);
  marker.textContent='\u200b';mirror.append(before,marker);document.body.append(mirror);
  const top=marker.offsetTop;
  mirror.remove();
  if(top<editor.scrollTop||top>editor.scrollTop+editor.clientHeight-30)editor.scrollTop=Math.max(0,top-40);
  const quoteY=editor.getBoundingClientRect().top+top-editor.scrollTop;
  if(quoteY<0||quoteY>window.innerHeight-30)
    window.scrollBy({top:quoteY-80,behavior:'instant'});

}
function locateReviewQuote(start,end){
  if(reviewEditing){selectReviewQuote(reviewEditor(),start,end);return}
  const paragraphs=$$('#reviewBasisContent .review-paragraph');
  const first=paragraphs.find(p=>Number(p.dataset.end)>start);
  const last=paragraphs.findLast(p=>Number(p.dataset.start)<end);
  if(!first||!last)return;
  const range=document.createRange();
  range.setStart(first.firstChild,Math.max(0,start-Number(first.dataset.start)));
  range.setEnd(last.firstChild,Math.min(last.textContent.length,end-Number(last.dataset.start)));
  const selection=window.getSelection();
  selection.removeAllRanges();selection.addRange(range);
  first.scrollIntoView({block:'nearest'});
}
function canManageRound(){
  return ['administrator','operator','approver'].includes(state?.session?.role)&&reviewDocument?.viewer_status!=='published';
}
function reviewProgress(d){
  const pending=d.comments.filter(reviewCommentOpen);
  const open=pending.length,count=d.reviewers.length;
  const conflict=pending.some(c=>c.overlap_ids?.length||c.start_offset===null);
  const needs=open||d.modified||d.record_alerts?.length;
  const label=conflict?'待裁定':open?'待处理批注':d.modified?'已修改 · 待复核':
    needs?'待复核':count===3?'全员已审阅':count?'审阅中':'等待审阅';
  return {open,count,color:needs?'orange':count?'blue':'red',label};
}
function reviewCommentOpen(c){
  return !c.deleted_at&&!c.applied_text&&!c.superseded_by&&!['不采纳','已被替代'].includes(c.disposition)&&
    (c.disposition!=='已采纳'||c.legacy_accepted===true);
}
function reviewCommentResult(c){
  if(c.deleted_at)return '已删除';
  const pending=reviewCommentOpen(c);
  if(pending&&!c.legacy_accepted)return '待处理';
  const result=pending?'旧版已采纳 · 待应用':c.superseded_by?'已被替代 · 批注 #'+c.superseded_by:c.disposition||'已采纳';
  const events=[[result,c.handled_by,c.handled_at]];
  if(c.legacy_handled_by||c.legacy_handled_at)
    events.unshift(['旧版采纳',c.legacy_handled_by,c.legacy_handled_at]);
  return events.map(([label,actor,time])=>[label,actor,time&&fmtDate(time)].filter(Boolean).join(' · ')).join('\n');
}
function reviewAppliedDetails(c){
  const details=document.createElement('details'),summary=document.createElement('summary');
  const corrected=c.applied_kind?.startsWith('corrected-');
  const method=(c.applied_kind||'replace').replace(/^corrected-/,''),ai=method.endsWith('rewrite');
  const insertion=method.startsWith('before-')?'段前补充':method.startsWith('after-')?'段后补充':'';
  const label=insertion?(ai?'AI ':'')+insertion:method==='wording-replace'?'结项等义措辞':ai?'按说明改写':'直接替换';
  details.className='review-applied';
  summary.textContent=(c.applied_manually?'手动采纳':'采纳')+' · '+label+(corrected?' · 已核对补正措辞':'');
  details.append(summary);
  for(const [label,text] of [['原文',c.applied_quote||c.quote],['修改说明',ai&&c.applied_instruction],[insertion?'补充内容':'改后',c.applied_text]]){
    if(!text)continue;
    const title=document.createElement('small'),p=document.createElement('p');
    title.textContent=label;p.textContent=text;details.append(title,p);
  }
  return details;
}
function renderRound(d){
  const lamp=$('#reviewLamp'),version=$('#reviewVersion'),history=$('#roundHistory');
  history.replaceChildren();lamp.hidden=true;version.textContent='';
  if(!d)return;
  version.textContent='V'+d.round_number;
  const {open,count,color,label}=reviewProgress(d);
  if(reviewQueueMode!=='published'&&d.viewer_status!=='published'&&
      (d.viewer_status==='pending'||open||d.modified)){
    lamp.hidden=false;lamp.dataset.color=color;
    lamp.textContent=label+(open?' '+open+' 条':'')+' · '+(d.modified?'原稿 ':'')+count+'/3';
    lamp.title=[d.modified?'正文已修改，待提交新一轮':'',...d.reviewers.map(name=>{
      const v=name===state.session.username?d.my_review:d.other_reviews.find(r=>r.username===name);
      return name+(v?.reviewed_at?' · '+fmtDate(v.reviewed_at):'');
    })].filter(Boolean).join('\n')||label;
  }
  d.history.forEach((v,i)=>{
    const panel=document.createElement('details'),title=document.createElement('summary');
    title.textContent='V'+(i+1)+' · '+v.comments.filter(c=>!c.deleted_at).length+' 条批注 · '+fmtDate(v.saved_at);
    panel.append(title);
    const block=(heading,text)=>{
      const el=document.createElement('details'),summary=document.createElement('summary'),p=document.createElement('p');
      summary.textContent=heading;p.textContent=text;el.append(summary,p);panel.append(el);
    };
    block('当轮原稿',v.content);
    if(v.diff)block('与下一版对比（− 删除 / + 新增）',v.diff);
    for(const c of v.comments){
      const p=document.createElement('p');
      p.textContent='#'+c.id+' · '+c.author+' · '+reviewCommentResult(c)+
        (c.deleted_at?'':'\n「'+c.quote+'」\n'+c.body);
      panel.append(p);
      if(c.applied_text)panel.append(reviewAppliedDetails(c));
    }
    const supporters=v.reviews.filter(r=>r.approved_at||r.decision==='approved');
    if(supporters.length)block('当轮同意草稿',supporters.map(r=>r.username+' · '+fmtDate(r.approved_at||r.reviewed_at)).join('\n'));
    block('当轮审阅记录',v.reviews.filter(r=>r.decision).map(r=>r.username+' · '+reviewDecisionText(r)+' · '+fmtDate(r.reviewed_at)).join('\n')||'无');
    history.prepend(panel);
  });
}
async function changeReviewRound(item,disposition){
  if(reviewBusy||!reviewDocument)return;
  if(reviewDirty())return reviewStatus('请先保存正文修改。');
  const d=reviewDocument;
  if(!item&&!confirm('已核对当前正文与最新决议？提交将归档本轮全部批注（含未处理项）和审阅记录，所有成员重新审阅，七天重新计时。'))return;
  reviewBusy=true;reviewControls();
  try{
    const result=await api(item?'/api/drafts/comment/resolve':'/api/drafts/round',{method:'POST',body:JSON.stringify({
      id:d.id,round_token:d.round_token,decision_stamp:d.decision_stamp,comment_id:item?.id,disposition
    })});
    if(!item){
      reviewQueueMode='pending';
      if(!await refreshReviewQueues({advance:true}))return;
      $$('[data-review-queue]').forEach(b=>b.classList.toggle('active',b.dataset.reviewQueue==='pending'));
      reviewIndex=reviewList.findIndex(x=>x.id===d.id);
      if(reviewIndex<0)return await showReviewItem({missing:true});
      await showReviewItem();
    }else applyReviewDocument(result);
    refreshRecords('review');
    reviewStatus(item?'批注已更新':'已提交 V'+result.round_number+'，开始新一轮审阅');
  }catch(e){reviewStatus(e.message)}
  finally{reviewBusy=false;reviewControls()}
}
$('#reviewNewRound').onclick=()=>changeReviewRound();
const reviewCommentKinds={
  rewrite:{label:'按说明改写',field:'修改说明',hint:'采纳时将选段、少量上下文和修改说明发送给已配置的 AI，只改写选段。失败时保留原稿。'},
  replace:{label:'直接替换',field:'替换后的原话',hint:'采纳时用你填写的原话替换选段，不调用 AI。只填正式措辞。'},
  note:{label:'仅讨论',field:'批注内容',hint:'保存讨论意见，不修改正文。需要采纳时再选择替换或改写。'}
};
function commentText(kind,body){
  const value=kind==='replace'?body:body.trim(),limit=kind==='replace'?100000:4000;
  if(!value.trim())throw new Error('请填写'+reviewCommentKinds[kind].field+'。');
  if(Array.from(value).length>limit)throw new Error(reviewCommentKinds[kind].field+'不能超过 '+limit.toLocaleString('en-US')+' 个字符。');
  return value;
}
function commentButton(group,label,handler,cls=''){
  const button=document.createElement('button');
  button.type='button';button.textContent=label;button.className=cls;button.onclick=handler;
  group.append(button);
  return button;
}
function commentCanApply(d,c){
  return d&&d.viewer_status!=='published'&&reviewQueueMode!=='published'&&reviewCommentOpen(c);
}
function commentProtectedRanges(d,start,end){
  return (d.protected_ranges||[]).filter(r=>start<r.end&&end>r.start);
}
function commentCanApplyManually(d,c){
  return commentCanApply(d,c)&&c.can_manual&&(!c.usd_change||c.can_confirm_usd);
}
function renderReviewComments(){
  const d=reviewDocument,comments=d?.comments||[],list=$('#reviewComments');
  const pending=comments.filter(reviewCommentOpen).length;
  $('#reviewCommentsToggle').textContent='批注（'+comments.filter(c=>!c.deleted_at).length+'）'+(pending?' · '+pending+' 待处理':'');
  const first=comments.find(c=>commentCanApplyManually(d,c)),launcher=$('#reviewApplyOpen');
  launcher.hidden=!first;
  launcher.onclick=first?()=>openReviewApply(d,first):null;
  list.replaceChildren();
  if(!comments.length){list.textContent=reviewQueueMode==='pending'?'选中草稿中的文字，即可添加批注。':'暂无批注。';return}
  const editable=reviewQueueMode==='pending'&&d.viewer_status==='pending';
  for(const item of comments){
    const row=document.createElement('article'),meta=document.createElement('small');
    row.className='review-comment'+(item.deleted_at?' deleted':'');row.dataset.commentId=item.id;
    meta.textContent='#'+item.id+' · '+item.author+' · '+fmtDate(item.created_at);
    if(item.updated_at)meta.textContent+=' · '+(item.updated_by||item.author)+' 编辑于 '+fmtDate(item.updated_at);
    row.append(meta);list.append(row);
    if(item.deleted_at){
      meta.textContent+=' · '+item.deleted_by+' 于 '+fmtDate(item.deleted_at)+' 删除';
      continue;
    }
    const detached=item.start_offset===null,open=reviewCommentOpen(item);
    const quote=commentButton(row,item.quote||'原文已变动',()=>{
      if(reviewDirty())return reviewStatus('请先保存当前修改，再定位批注。');
      const points=Array.from(d.draft_content);
      locateReviewQuote(points.slice(0,item.start_offset).join('').length,points.slice(0,item.end_offset).join('').length);
      reviewControls();
    },'review-comment-quote');
    quote.disabled=detached;quote.title=detached?'原文已变动':'定位到正文';
    const kind=reviewCommentKinds[item.kind]||reviewCommentKinds.note;
    const label=document.createElement('strong'),body=document.createElement('p');
    const legacy=open&&item.legacy_accepted;
    label.textContent=legacy?reviewCommentResult(item):item.legacy_handled_by||item.legacy_handled_at?'旧版批注':kind.label;
    if(legacy)label.className='comment-alert';
    body.textContent=item.body;row.append(label,body);
    if(!open){
      const result=document.createElement('small');
      result.textContent=reviewCommentResult(item);row.append(result);
      if(item.applied_text)row.append(reviewAppliedDetails(item));
      continue;
    }
    if(!commentCanApply(d,item))continue;
    const group=document.createElement('div');group.className='review-comment-actions';
    const tips=[];
    if(item.usd_change)tips.push(item.can_confirm_usd?'请核对金额后手动应用。':'待联络员确认金额。');
    if(detached)tips.push('原文已变动，需要手动重选。');
    else if(commentProtectedRanges(d,item.start_offset,item.end_offset).length){
      tips.push(item.can_manual?'原文含已确认的决议或资金明细，可手动在整段前后补充理由。':'此处含已确认的决议或资金明细，请由联络员手动处理。');
    }
    else if(item.overlap_ids?.length)tips.push('与批注 #'+item.overlap_ids.join('、#')+' 重叠，待手动裁定。');
    else if(!legacy&&!item.usd_change&&item.can_adopt){
      const addAdoptButton=(target,mode)=>{
        const button=commentButton(target,mode==='replace'?'采纳并替换':'采纳并改写',()=>applyReviewComment(d,item,mode),'primary');
        button.dataset.adoptKind=mode;
      };
      if(item.kind==='replace'||item.kind==='rewrite'){
        addAdoptButton(group,item.kind);
        tips.push(item.kind==='rewrite'?reviewCommentKinds.rewrite.hint:'将选段直接替换为批注原话。');
      }else{
        const choose=document.createElement('details'),summary=document.createElement('summary');
        summary.textContent='选择采纳方式';choose.append(summary);
        addAdoptButton(choose,'replace');addAdoptButton(choose,'rewrite');
        const help=document.createElement('small');
        help.textContent='替换会直接使用批注原话。'+reviewCommentKinds.rewrite.hint;
        choose.append(help);group.append(choose);
      }
      if(d.approvals?.length)tips.push('修改将清除旧稿同意。');
    }
    if(commentCanApplyManually(d,item)){
      const manual=commentButton(group,legacy?'手动应用':'手动采纳',()=>openReviewApply(d,item),legacy?'primary':'comment-manual');
      manual.dataset.manualApply='';
    }
    if(canManageRound())commentButton(group,'不采纳',()=>changeReviewRound(item,'不采纳'));
    if(!legacy&&editable&&item.author===state.session?.username){
      commentButton(group,'编辑',()=>openReviewCommentEditor(item));
      commentButton(group,'删除',()=>deleteReviewComment(item),'danger');
    }
    if(tips.length){
      const hint=document.createElement('small');
      hint.textContent=tips.join('');if(item.usd_change||detached||item.overlap_ids?.length)hint.className='comment-alert';
      row.append(hint);
    }
    if(group.childElementCount)row.append(group);
  }
}
function reviewSelectionPoints(text,start,end){
  return {start:Array.from(text.slice(0,start)).length,end:Array.from(text.slice(0,end)).length,quote:text.slice(start,end)};
}
function reviewReadyToApply(d,item){
  if(reviewBusy||d!==reviewDocument||!commentCanApply(d,item))return false;
  if(!reviewDirty())return true;
  reviewStatus('请先保存当前修改，再采纳批注。');
  toast('有未保存的修改，请先保存正文。',true);
  return false;
}
async function applyReviewComment(d,item,kind,manualChanges=null){
  if(!reviewReadyToApply(d,item))return;
  const manual=!!manualChanges,dialog=$('#reviewApplyDialog');
  if(manual?!commentCanApplyManually(d,item):(!item.can_adopt||item.usd_change||item.legacy_accepted||item.overlap_ids?.length||item.start_offset===null))return;
  const insert=['before','after'].includes(manualChanges?.position);
  const progress=insert?'补充中':kind==='rewrite'?'改写中':'替换中';
  reviewBusy=true;reviewControls();
  reviewStatus(progress+'…');
  const lamp=$('#reviewLamp');
  lamp.hidden=false;lamp.dataset.color='orange';lamp.textContent=progress+' · 批注 #'+item.id;
  if(manual){
    $('#reviewApplyFields').disabled=true;
    $('#reviewApplyError').textContent='';
    $('#reviewApplyStatus').textContent=progress+'…';
  }
  const trigger=$('.review-comment[data-comment-id="'+item.id+'"] [data-adopt-kind="'+kind+'"]');
  if(!manual&&trigger)trigger.textContent=progress+'…';
  try{
    const next=await api('/api/drafts/comment/apply',{method:'POST',body:JSON.stringify({
      id:d.id,revision:d.revision,round_token:d.round_token,decision_stamp:d.decision_stamp,
      comment_id:item.id,kind,manual,...manualChanges
    })});
    if(d!==reviewDocument||d.id!==next.id)return;
    if(manual)dialog.close();
    applyReviewDocument(next);
    refreshRecords('review');
    const updated=$('.review-comment[data-comment-id="'+item.id+'"] .review-applied');
    if(updated){updated.open=true;updated.querySelector('summary').focus({preventScroll:true})}
    const message=insert?'已补充独立段落，原文保留。请复核新措辞。':'已'+(kind==='rewrite'?'改写':'替换')+'选段，请复核新措辞。';
    reviewStatus(message);toast(message);
  }catch(error){
    const message=error.message;
    if(manual)$('#reviewApplyError').textContent=message;
    else toast(message,true);
    reviewStatus(message);
    if(manual&&error.status===409)return error.usd_change;
  }finally{
    if(manual){$('#reviewApplyFields').disabled=false;$('#reviewApplyStatus').textContent=''}
    if(reviewDocument===d){
      renderRound(d);
      if(trigger)trigger.textContent=kind==='rewrite'?'采纳并改写':'采纳并替换';
    }
    reviewBusy=false;reviewControls();
  }
}
function openReviewApply(d,item){
  if(!reviewReadyToApply(d,item)||!commentCanApplyManually(d,item))return;
  const dialog=$('#reviewApplyDialog'),selector=$('#reviewApplyComment'),kind=$('#reviewApplyKind');
  const body=$('#reviewApplyBody'),target=$('#reviewApplyDraft'),warning=$('#reviewApplyWarning');
  const submit=$('#reviewApplySubmit'),error=$('#reviewApplyError');
  const legacy=$('#reviewApplyLegacy'),usd=$('#reviewApplyUsd'),confirmUsd=$('#reviewApplyConfirmUsd');
  const choices=d.comments.filter(c=>commentCanApplyManually(d,c));
  const drafts=new Map();
  const position=$('#reviewApplyPosition'),protection=$('#reviewApplyProtection'),wording=$('#reviewApplyWording');
  const repair=$('#reviewApplyRepair');
  const inserting=()=>['before','after'].includes(position.value);
  const preset=()=>position.value==='wording';
  let current,selection,usdPreview;
  selector.replaceChildren(...choices.map(c=>new Option('#'+c.id+' · '+c.author+' · '+c.body.slice(0,60),c.id)));
  selector.value=item.id;
  target.value=d.draft_content;
  function updateSubmit(){
    submit.disabled=(!preset()&&!kind.value)||(current.start_offset===null&&!selection)||
      !!(usdPreview&&(!current.can_confirm_usd||!confirmUsd.checked));
  }
  function showPreview(change){
    // Only the server can supply the exact amount, punctuation and final replacement.
    usdPreview=change;
    confirmUsd.checked=false;confirmUsd.disabled=!change||!current.can_confirm_usd;
    usd.hidden=!change;
    $('#reviewApplyUsdAmount').textContent=change?change.before+' → '+change.after:'';
    $('#reviewApplyUsdPreview').textContent=change?'实际替换　「'+(selection?.quote??current.quote)+'」 → 「'+change.replacement+'」':'';
    const mode=reviewCommentKinds[kind.value];
    $('#reviewApplyLabel').textContent=change?'建议金额':mode?.field||'批注内容';
    let hint=mode?.hint||'请选择如何应用这条批注。';
    if(inserting()){
      $('#reviewApplyLabel').textContent=kind.value==='replace'?'补充正文':'补充说明';
      if(kind.value==='rewrite')hint='将选段和说明发送给已配置的 AI，按原文语言拟写一段理由。只补充依据，不重复或更改决议、金额及付款安排。';
      if(kind.value==='replace')hint='直接插入一段可公开的正文，不调用 AI。请勿增加新的决议、金额或付款条件。';
    }
    if(preset())hint='仅采用上方预览措辞，不调用 AI。验收范围、资金明细和原决议保持不变。';
    if(change)hint=current.can_confirm_usd?'保留美元符号及标点。':'待联络员确认金额。';
    else if(current.usd_change&&kind.value==='rewrite')hint='修改金额请使用直接替换。'+hint;
    else if(current.usd_change&&kind.value==='replace')hint='提交时将重新核对金额。如有金额变更，需再次确认。';
    $('#reviewApplyHint').textContent=hint+(d.approvals?.length?'修改将清除旧稿同意。':'')+'本轮审阅记录保留。';
    submit.textContent=kind.value==='rewrite'?'确认改写并替换':kind.value==='replace'?'确认替换':'确认应用';
    if(inserting())submit.textContent=kind.value==='rewrite'?'确认生成并补充':'确认补充';
    if(preset())submit.textContent='确认采用预览措辞';
    updateSubmit();
  }
  function resetPreview(){
    error.textContent='';
    const original=position.value==='replace'&&kind.value==='replace'&&current.start_offset!==null&&body.value===current.body;
    showPreview(original?current.usd_change:null);
  }
  function updateTarget(){
    const previous=selection;
    selection=null;
    let start=current.start_offset,end=current.end_offset;
    if(start===null){
      const range=reviewSelectionPoints(target.value,target.selectionStart,target.selectionEnd);
      if(range.quote.trim())selection=range;
      $('#reviewApplyQuote').textContent=selection?'已选中 · '+selection.quote:'尚未选中文字';
      start=selection?.start;end=selection?.end;
    }
    const ranges=commentProtectedRanges(d,start,end),locked=!!ranges.length;
    const offer=ranges.length===1&&ranges[0].start===start&&ranges[0].opening_end===end&&ranges[0].wording;
    const needsRepair=ranges.some(r=>r.needs_repair);
    position.options[0].disabled=locked;
    position.options[3].disabled=position.options[3].hidden=!offer;
    position.options[3].textContent=needsRepair?'仅按原决议修正结项措辞':'仅调整结项决定的措辞';
    if((locked&&position.value==='replace')||(preset()&&!offer))position.value=locked?'after':'replace';
    position.disabled=!!current.usd_change;
    protection.hidden=!locked;
    protection.textContent=locked?'已确认的决议和资金明细会整段保留。可在整段前后补充独立理由。变更事实请回原决议核对。':'';
    if(needsRepair)protection.textContent=offer?'原决议要求结项后补正，旧稿未说明。请核对下方建议措辞，金额和付款状态保持不变。':'请回原决议核对补正要求，选择完整的结项决定首段处理或按原文档类型重新起草。';
    const canRepair=inserting()&&needsRepair&&!!offer;
    repair.closest('label').hidden=!canRepair;
    if(!canRepair||previous?.start!==selection?.start||previous?.end!==selection?.end)repair.checked=false;
    wording.hidden=!preset()&&!canRepair;wording.textContent=wording.hidden?'':offer;
    kind.disabled=body.disabled=preset();
    kind.closest('label').hidden=body.closest('label').hidden=preset();
    kind.options[1].textContent=inserting()?'直接填写正文':'直接替换';
    kind.options[2].textContent=inserting()?'按说明生成补充段落':'按说明改写';
    const overlaps=inserting()&&!repair.checked?[]:d.comments.filter(c=>c.id!==current.id&&reviewCommentOpen(c)&&
      (selection?c.start_offset!==null&&c.start_offset<end&&c.end_offset>start:current.overlap_ids?.includes(c.id)));
    warning.replaceChildren();warning.hidden=!overlaps.length;
    if(overlaps.length){
      const message=document.createElement('strong');
      message.textContent='下列批注与选段重叠。确认后将标为「已被替代」，原意见保留。';
      warning.append(message);
      for(const other of overlaps){
        const p=document.createElement('p');
        p.textContent='#'+other.id+' · '+other.author+'　'+other.body;
        warning.append(p);
      }
    }
    if(previous?.start!==selection?.start||previous?.end!==selection?.end)resetPreview();
    else updateSubmit();
  }
  function selectComment(){
    if(current)drafts.set(current.id,{body:body.value,kind:kind.value,position:position.value,start:target.selectionStart,end:target.selectionEnd});
    current=choices.find(c=>c.id===Number(selector.value));
    const saved=drafts.get(current.id);
    repair.checked=false;
    position.value=saved?.position||'replace';
    kind.value=saved?saved.kind:current.usd_change?'replace':
      !current.legacy_accepted&&['replace','rewrite'].includes(current.kind)?current.kind:'';
    body.value=saved?.body??current.body;
    legacy.hidden=!current.legacy_accepted;
    legacy.textContent=current.legacy_accepted?reviewCommentResult(current):'';
    $('#reviewApplyOriginal').textContent='原选段 · '+current.quote;
    $('#reviewApplyTarget').hidden=current.start_offset!==null;
    target.setSelectionRange(saved?.start??0,saved?.end??0);
    updateTarget();resetPreview();
  }
  target.onselect=target.onmouseup=target.onkeyup=updateTarget;
  position.onchange=()=>{updateTarget();resetPreview()};
  repair.onchange=updateTarget;
  selector.onchange=selectComment;kind.onchange=body.oninput=resetPreview;
  confirmUsd.onchange=updateSubmit;
  $('#reviewApplyForm').onsubmit=async event=>{
    event.preventDefault();
    if(reviewBusy||(!preset()&&!kind.value))return;
    updateTarget();
    if(submit.disabled)return;
    try{
      const changes={body:preset()?wording.textContent:commentText(kind.value,body.value),...selection};
      if(position.value!=='replace')changes.position=position.value;
      if(repair.checked)changes.repair_wording=wording.textContent;
      if(usdPreview)changes.usd_confirmation=usdPreview;
      const revised=await applyReviewComment(d,current,preset()?'replace':kind.value,changes);
      if(!dialog.open)return;
      showPreview(revised||usdPreview);
      if(revised){
        usd.scrollIntoView({block:'nearest'});
        confirmUsd.focus({preventScroll:true});
      }
    }catch(e){error.textContent=e.message}
  };
  $('#reviewApplyCancel').onclick=()=>dialog.close();
  dialog.oncancel=e=>{if(reviewBusy)e.preventDefault()};
  dialog.onclose=()=>{
    if(dialog.open)return;
    target.onselect=target.onmouseup=target.onkeyup=selector.onchange=kind.onchange=null;
    body.oninput=confirmUsd.onchange=position.onchange=repair.onchange=null;
    usd.hidden=true;confirmUsd.checked=false;
    $('#reviewApplyForm').onsubmit=null;target.value=body.value='';
    selector.replaceChildren();warning.replaceChildren();
  };
  selectComment();
  dialog.showModal();dialog.scrollTop=0;
  (current.start_offset===null?target:kind).focus({preventScroll:true});
}
function splitReviewParagraphs(text){
  const parts=[],separator=/\n[ \t]*\n(?:[ \t]*\n)*/g;
  let start=0;
  for(const gap of text.matchAll(separator)){
    const block=text.slice(start,gap.index);
    if(block.trim())parts.push({text:block,start,end:gap.index});
    start=gap.index+gap[0].length;
  }
  if(text.slice(start).trim())parts.push({text:text.slice(start),start,end:text.length});
  return parts;
}
function reviewHistoryEvidence(value,closing=false){
  const context=value.basis.draft_context,history=context.history;
  const key=closing?context.ending_key:history.opening_key;
  const labels={
    first:context.kind==='pre_review'?'首次预审反馈':'首次委员会回复',
    follow_up:'后续跟进 · 无申请人新回复',
    reply:'后续跟进 · 申请人已回复',
    neutral:'历史不完整或待核对'
  };
  const topic=String(value.topic_id||'');
  const tracking=history.tracking_check,links=[],seen=new Set();
  function addFloor(title,number){
    if(!/^\d+$/.test(topic)||!Number.isSafeInteger(number)||number<2||seen.has(number))return;
    seen.add(number);
    links.push({label:title+' #'+number,url:'https://talk.nervos.org/t/topic/'+topic+'/'+number});
  }
  const committeeFloor=history.committee_posts?.at(-1);
  const matchedStage=tracking?.matched?.find(item=>item.post_number===committeeFloor);
  const latestStage=tracking?.matched?.at(-1);
  addFloor(matchedStage?'委员会回复 · '+matchedStage.statuses.join(' / '):'委员会回复',committeeFloor);
  addFloor('申请人回复',history.applicant_reply);
  addFloor('联络员预审',history.liaison_posts?.at(-1));
  if(latestStage)addFloor('阶段历史 · '+latestStage.statuses.join(' / '),latestStage.post_number);

  const notes=[labels[key]||'按生成时的 Talk 公开回复判断'];
  if(tracking?.unconfirmed?.length)notes.push('阶段历史待核对 '+tracking.unconfirmed.map(floor=>'#'+floor).join('、'));
  else if(!history.history_complete)notes.push('生成时抓到的 Talk 回复可能不完整');
  else if(tracking?.tag_only&&key==='neutral')notes.push('阶段历史仅有分类标签，缺少对应的公开回复');
  else if(key==='first')notes.push('生成时可见的楼层中没有委员会回复');
  return {label:closing?'收尾 · 回复历史':'开场 · 回复历史',text:notes.join('\n'),links};
}
function reviewMeetingSources(basis){
  const decision=basis.resolution;
  const inputs=[];
  const add=(label,text,url)=>{if(text||url)inputs.push({label,text,url})};
  const opinions=basis.committee_opinions;
  for(const item of opinions?.items||[])
    add('会前意见 · '+reviewWeekLabel(opinions.week),describeCommitteeOpinion(item));
  if(decision){
    const rows=[basis.meeting_date,basis.meeting_title].filter(Boolean);
    if(Number.isInteger(basis.resolution_index))rows.push('第 '+(basis.resolution_index+1)+' 条决议');
    if(decision.decision)rows.push('结论：'+decision.decision);
    if(decision.round)rows.push('轮次：'+decision.round);
    const proof=basis.draft_context?.settlement_receipt;
    if(decision.budget)rows.push((proof?'本次已付 · ':decision.review_scene?'本次批准 · ':'预算：')+decision.budget);
    if(decision.review_scene){
      rows.push(MinutesTable.sceneNames[decision.review_scene],
        MinutesTable.replyLabel({...decision,settlement_receipt:proof},basis.notice_format || basis.draft_context?.notice_format));
      if(decision.grant_ckb)rows.push('立项总额 '+decision.grant_usd+' USD · 锁定 '+decision.grant_ckb+' CKB',
        (proof?'尾款前实付 ':'实付 ')+decision.paid_ckb+' CKB · 已批未付 '+decision.reserved_ckb+' CKB');
      if(proof && /^0x[a-f0-9]{64}$/.test(proof.tx_hash))add('尾款交易',proof.amount+' CKB','https://explorer.nervos.org/en/transaction/'+proof.tx_hash);
      add('申请人诉求'+(decision.request_floor?' · 第 '+decision.request_floor+' 楼':''),decision.request_summary);
      add('交付核验记录',decision.checklist);
      add('后续要求',decision.follow_up);
    }
    add('会议决议',rows.join('\n'),decision.talk_url);
    add('本轮决议备注',decision.note);
  }
  return inputs;
}
function reviewSharedSources(value){
  const basis=value.basis||{},context=basis.draft_context,decision=basis.resolution;
  const materials=context?.materials||{},references=context?.sources||[];
  const inputs=reviewMeetingSources(basis);
  const add=(label,text,url)=>{if(text||url)inputs.push({label,text,url})};
  add('三项起草依据',draftSituationLines(context?.draft_situation).join('\n'));
  add('预审分析',value.analysis);
  add('起草人补充',materials.supplement);
  if(materials.applicant_reply)
    add('申请人跟帖 #'+materials.applicant_reply.floor,materials.applicant_reply.text,
      TALK_ORIGIN+'/t/'+value.topic_id+'/'+materials.applicant_reply.floor);
  for(const item of materials.forum_weekly?.entries||[]){
    add('巡查周报 · '+item.title,item.summary,item.links[0]?.url);
  }
  if(materials.ckb_price_usd)add('起草时换算参考','1 CKB = '+materials.ckb_price_usd+' USD');
  if(context||decision)add('提案主帖',materials.proposal_excerpt,value.source_url);
  for(const item of references)add([item.file,item.heading].filter(Boolean).join(' · '),item.content);
  return inputs;
}
function reviewEvidenceCard(sources){
  const long=sources.length>1||sources.some(item=>(item.text||'').length>160||(item.links||[]).length>2);
  const card=document.createElement(long?'details':'div');card.className='review-evidence-card';
  if(long){
    const summary=document.createElement('summary');
    summary.textContent=sources.length===1?sources[0].label:'展开 '+sources.length+' 条依据';
    card.append(summary);
  }
  for(const item of sources){
    const entry=document.createElement('div');entry.className='review-evidence-entry';
    if(!long||sources.length>1){
      const heading=document.createElement('strong');heading.textContent=item.label;entry.append(heading);
    }
    if(item.text){
      const body=document.createElement('p'),text=item.text;
      body.className='review-basis-text';body.textContent=text;entry.append(body);
    }
    for(const linkSpec of [...(item.links||[]),{label:'打开原文 ↗',url:item.url}]){
      if(!/^https:\/\/talk\.nervos\.org\/t\/[^<>\s]+$/i.test(linkSpec.url||''))continue;
      const link=document.createElement('a');
      link.className='review-basis-link';link.textContent=linkSpec.label;link.href=linkSpec.url;
      link.target='_blank';link.rel='noopener noreferrer';entry.append(link);
    }
    card.append(entry);
  }
  return card;
}
function writingDetails(value,context){
  const w=context.writing,approval=context.approval;
  const panel=document.createElement('details'),summary=document.createElement('summary');
  const labels={auto:'自动判断',edit:'原稿润色',compose:'综合整理',brief:'简短起草'};
  panel.append(summary);
  const line=text=>{const p=document.createElement('p');p.textContent=text;panel.append(p)};
  if(approval){
    summary.textContent='起草依据 · '+approvalSummary(approval);
    if(approval.scope)line(approval.scope);
    if(approval.rate)line(['起草时单价 · 1 CKB = '+approval.rate+' USD',approval.rate_source,
      approval.rate_as_of&&fmtDate(approval.rate_as_of*1000)].filter(Boolean).join(' · '));
    if(['milestone','standard'].includes(approval.schedule)){
      const first=approval.first_percent??20;
      line('首款 '+first+'% · 余款 '+(100-first)+'% '+(approval.schedule==='milestone'?'按里程碑拨付':'按需申请'));
    }
    for(const warning of approval.warnings||[])line('⚠ '+warning);
  }else{
    summary.textContent='起草依据 · '+labels[w.mode]+(w.manual?'（手选）':'（自动）')+
      (w.base?' · 底稿 '+w.base:'')+(w.warnings.length?' · ⚠ 请核对':'');
    const votes=Object.entries(w.votes).map(([name,n])=>name+' '+n).join('，');
    line('口吻 '+w.role+' · 署名 '+(context.signer?.name||'本地模板')+' · '+w.outcome+
         (votes?'（会前表态 '+votes+'）':'')+' · '+(w.position==='first'?'先表态':'先讲理由'));
    if(w.outcome==='拒绝'){
      line((w.invitation?'允许邀请重提':'不邀请重提')+'，可保留有依据的建设性建议');
      if(w.invitation_source&&!w.warnings.includes(w.invitation_source))line('重提依据 · '+w.invitation_source);
    }
    const other=w.candidates.filter(id=>id!==w.base);
    if(other.length)line('参考意见 '+other.join('、'));
    if(w.reference.length)line('仅供核对 '+w.reference.join('、'));
    if(w.excluded.length)line('未采用 '+w.excluded.join('、'));
    for(const warning of w.warnings)line('⚠ '+warning);
  }
  if(value.published_post_id||value.viewer_status==='published'||reviewQueueMode==='published')return panel;
  const mode=document.createElement('select'),base=document.createElement('select');
  if(!approval){
    mode.setAttribute('aria-label','起草方式');base.setAttribute('aria-label','正文底稿');
    for(const [key,label] of Object.entries(labels))if(key!=='edit'||w.candidates.length)mode.add(new Option(label,key));
    base.add(new Option('自动选底稿',''));
    for(const id of w.candidates)base.add(new Option(id,id));
    mode.value=w.manual?w.mode:'auto';base.value=w.base;
    mode.onchange=()=>{base.hidden=mode.value!=='edit'};mode.onchange();
    panel.append(mode,base);
  }
  const run=document.createElement('button');
  run.type='button';run.textContent=approval?'核对立项信息并重新起草':'重新生成当前草稿';
  run.onclick=()=>regenerateReviewDraft(value,run,mode,base);
  panel.append(run);
  return panel;
}
$('#reviewApprovalRewrite').onclick=()=>{
  if(!canManageRound()||!reviewDocument?.basis?.draft_context?.approval)return;
  return regenerateReviewDraft(reviewDocument,$('#reviewApprovalRewrite'));
};
async function regenerateReviewDraft(value,run,mode,base){
  const d=reviewDocument;
  if(reviewBusy||!d||d.id!==value.id||d.published_post_id||d.viewer_status==='published'||reviewQueueMode==='published')return;
  if(reviewDirty())return toast('请先保存正在编辑的正文',true);
  const b=d.basis,c=b.draft_context;
  // Older snapshots stored the effective voice without the manual selection flag.
  const manual=c.style_manual??(c.style_character!==c.signer?.character_id);
  const previous=manual?c.style_character:'';
  const character=previous&&state.characters?.some(p=>p.enabled&&p.id===previous)?previous:'';
  if(!confirm(rewriteConfirmation(d.reply_number,c.signer,character,character?'':previous)))return;
  const payload={topic_id:d.topic_id,template:d.template,
    ...(b.standalone?{standalone:true}:{opinion_week:d.reply_week,opinion_fingerprint:b.committee_opinions?.fingerprint||''}),
    character,target_id:d.id,target_revision:d.revision,
    supplement:c.materials?.supplement||'',knowledge_mode:c.knowledge_mode,use_weekly_report:!!c.materials?.forum_weekly};
  if(!c.approval)Object.assign(payload,{writing_mode:mode.value,writing_base:mode.value==='edit'?base.value:''});
  if((c.approval||b.standalone)&&!b.meeting_id&&!b.committee_opinions&&c.draft_situation){
    const {request,conclusion}=c.draft_situation;
    if(request?.source==='委员指定')payload.draft_matter=request.ids[0];
    if(conclusion?.source==='委员指定')payload.draft_outcome=conclusion.id;
  }
  if(b.meeting_id)Object.assign(payload,{meeting_id:b.meeting_id,resolution_index:b.resolution_index,
    resolution_fingerprint:c.writing?.resolution_fingerprint});
  else if(!b.standalone&&c.committee_opinions?.formal_review&&!b.committee_opinions?.confirmed_majority){
    payload.confirm_formal_review=true;payload.draft_outcome=c.draft_situation.conclusion.id;
  }
  reviewBusy=true;run.disabled=true;reviewControls();reviewStatus('正在重新起草…');
  try{
    const result=await requestReplyDraft(payload);
    if(!result){reviewStatus('已取消起草，保留原稿');return}
    if(!await refreshReviewQueues({advance:true}))return;
    reviewBusy=false;
    if(await selectReviewQueue('pending',0,d.id))toast('已重新生成并退回待审阅');
  }catch(e){reviewStatus(e.message);toast(e.message,true)}
  finally{reviewBusy=false;run.disabled=false;reviewControls()}
}

function renderReviewBasis(value){
  const box=$('#reviewBasis'),basisContent=$('#reviewBasisContent');
  box.hidden=!value||reviewEditing;
  const text=value?reviewEditor().value:null;
  if(value&&text===reviewAlignedText)return;
  reviewAlignedText=text;basisContent.replaceChildren();
  $('#reviewSharedBasis').replaceChildren();
  if(!value)return;

  const basis=value.basis||{},context=basis.draft_context||{},materials=context.materials||{};
  globalThis.WritingReview?.evidence(basisContent,context.evidence_review);
  if(context.writing||context.approval)basisContent.append(writingDetails(value,context));
  appendLiaisonStyle(basisContent,context.liaison_style);
  appendReplyBrief(basisContent,context.reply_brief);
  for(const warning of context.quality_warnings||[]){
    const item=document.createElement('p');item.textContent='⚠ '+warning;basisContent.append(item);
  }
  const mapped=basis.paragraph_evidence;
  const paragraphs=splitReviewParagraphs(text);
  const counts=new Map();
  for(const part of paragraphs){
    const key=part.text.trim();
    counts.set(key,(counts.get(key)||0)+1);
  }
  const byText=new Map((mapped?.paragraphs||[]).map(item=>[item.text,item.source_ids]));
  const shared=reviewSharedSources(value);
  const automatic=new Map();
  function matchAutomatic(block,offset,source){
    const parts=splitReviewParagraphs(block||'');
    if(!parts.length||offset<0||!parts.every((part,i)=>part.text.trim()===paragraphs[offset+i]?.text.trim()))return false;
    for(let i=0;i<parts.length;i++)automatic.set(offset+i,source);
    return true;
  }
  if(context.opening&&context.history&&matchAutomatic(context.opening,0,reviewHistoryEvidence(value))){
    const applicant=/@[\w.-]+/.exec(paragraphs[0].text)?.[0];
    if(splitReviewParagraphs(context.opening).length>1){
      automatic.set(0,{label:'称呼 · 提案主帖',text:applicant?'主帖申请人 '+applicant:'通用称呼',url:value.source_url});
    }
  }
  const signatureCount=splitReviewParagraphs(materials.closing||'').length;
  matchAutomatic(materials.closing,paragraphs.length-signatureCount,
    {label:'模板署名',text:value.template||'起草模板'});
  if(context.ending&&context.history){
    const end=paragraphs.length-splitReviewParagraphs(context.ending).length;
    const source=reviewHistoryEvidence(value,true);
    if(!matchAutomatic(context.ending,end-signatureCount,source))matchAutomatic(context.ending,end,source);
  }
  for(const [index,part] of paragraphs.entries()){
    const row=document.createElement('div');row.className='review-basis-row';
    const left=document.createElement('div');left.className='review-basis-side';
    const body=document.createElement('p');body.className='review-paragraph';body.textContent=part.text;
    body.dataset.start=part.start;body.dataset.end=part.end;
    const key=part.text.trim();
    const ids=counts.get(key)===1?byText.get(key):null;
    const entries=ids?.length?ids.map(id=>mapped.sources[id]).filter(Boolean):automatic.has(index)?[automatic.get(index)]:[];
    if(entries.length){
      left.append(reviewEvidenceCard(entries));
    }else if(shared.length){
      const button=document.createElement('button');
      button.type='button';button.className='review-shared-basis-button';
      button.textContent='整稿材料';
      button.title='本段未保存独立依据';
      button.onclick=()=>{
        $('#reviewSharedBasis').replaceChildren(...shared.map(item=>reviewEvidenceCard([item])));
        $('#reviewSharedBasisDialog').showModal();
      };
      left.append(button);
    }else{
      const missing=document.createElement('span');missing.className='muted';
      missing.textContent='无起草依据';left.append(missing);
    }
    row.append(left,body);basisContent.append(row);
  }
}
function renderReviewPublication(draft){
  globalThis.SparkPublication?.schedule(draft);
  const link=$('#reviewPublishedLink'),candidates=$('#reviewPublicationCandidates');
  link.hidden=!draft?.published_url;
  link.href=draft?.published_url||'#';
  link.textContent=draft?.published_floor?`已发布 · 第 ${draft.published_floor} 楼 ↗`:'';
  $('#reviewPublicationUrl').value=draft?.published_url||'';
  candidates.replaceChildren();
  const matches=JSON.parse(draft?.publication_candidates||'[]');
  candidates.hidden=!matches.length;
  if(matches.length)candidates.append('待核对回复（相似度仅供参考，请核对结论、金额及链接） ');
  for(const match of matches){
    const a=document.createElement('a');
    a.href=match.url;a.target='_blank';a.rel='noreferrer';
    a.textContent=`第 ${match.post_number} 楼（${Math.round(match.similarity*100)}%） ↗`;
    candidates.append(a,' ');
  }
}
function applyReviewDocument(value){
  if(value.id===reviewDocument?.id&&value.decision_stamp===undefined){
    for(const key of ['decision_stamp','record_alerts','record_notices'])value[key]=reviewDocument[key];
  }
  reviewDocument=value;
  globalThis.SparkMeeting?.draftChanged(value);
  followReviewDraft();
  renderRound(value);
  const warning=$('#recordWarning'),alerts=[...(value.record_alerts||[]),...(value.record_notices||[])];
  if(value.modified&&!value.published_url)alerts.push('有修改待提交 · 原审阅记录仅对应本轮原稿');
  warning.hidden=!alerts.length;warning.textContent=alerts.join(' · ');
  renderReviewPublication(value);
  if(reviewEditor().value!==value.draft_content)reviewEditor().value=value.draft_content;
  renderReviewBasis(value);renderReviewComments();renderReviewPeers(value);reviewControls();
}
async function openReviewQueue({fromReminder=false}={}){
  if(!mayLeaveReview())return;
  try{
    const current=$('#view-review').classList.contains('active')&&reviewDocument;
    if(await refreshReviewQueues({opening:true})===false)return;
    if(current&&reviewIndex<0)return;
    if(!switchView('review'))return;
    setReviewMode('draft');
    if(fromReminder){
      // Reconcile the badge with the fresh cross-week queue, not a previous filter.
      reviewWeek='*';reviewCategory='';$('#publishedWeek').value='';
      const work=$('#publicationWork');
      work.open=!reviewQueues.pending.length&&!!$('#reviewDueBadge')&&!work.hidden;
      if(work.open)$('#publicationSummary').focus();
      await selectReviewQueue('pending');
    }else await selectReviewQueue(reviewQueueMode,current?reviewIndex:0);
  }catch(e){toast(e.message,true)}
}
async function loadReviewProposal(){
  const d=reviewDocument,ticket=reviewTicket,view=$('#reviewProposal'),currentSession=captureReadSession();
  if(!d||proposalRequested||!['all','proposal'].includes(reviewMode))return;
  proposalRequested=true;view.textContent='正在加载提案原文…';
  try{
    const v=await api(`/api/drafts/item?id=${d.id}`);
    if(ticket!==reviewTicket||!currentSession()||!sameReviewItem(d,reviewDocument))return;
    if(!sameReviewItem(d,v))throw new Error('原帖与当前草稿不匹配，请重新打开核对。');
    view.textContent=v.proposal?.posts?.length?v.proposal.posts.map(post=>`【#${post.post_number} · ${post.username} · ${(post.created_at||'').slice(0,10)}】\n${post.text}`).join('\n\n'):`（提案原文加载失败：${v.proposal_error||'未知错误'}）`;
  }catch(e){if(ticket===reviewTicket&&currentSession()){proposalRequested=false;view.textContent='加载失败：'+e.message}}
}
async function showReviewItem({missing=false,expectedRound=null}={}){
  const ticket=++reviewTicket,currentSession=captureReadSession();
  miFollowTopic=null;
  reviewOrphanedEdit=missing&&reviewDirty();
  reviewDocument=null;proposalRequested=false;renderRound(null);$('#recordWarning').hidden=true;
  setReviewEditing(reviewOrphanedEdit);
  if(!reviewOrphanedEdit)reviewEditor().value='';
  $('#reviewProposal').textContent='';
  renderReviewBasis(null);renderReviewComments();renderReviewPeers(null);reviewControls();
  renderReviewPublication(null);renderReviewMeetings(null);
  $('#reviewTitle').title='';
  if(missing){
    reviewIndex=-1;followReviewDraft();
    $('#reviewCounter').textContent='— / '+reviewList.length;
    $('#reviewReplyCategory').hidden=true;
    $('#reviewOpenOriginal').removeAttribute('href');
    const message='这份草稿已离开当前列表。'+(reviewOrphanedEdit?'请先复制保留的正文，再重新选择。':'请重新选择草稿。');
    reviewStatus(message);toast(message,true);reviewControls();return;
  }
  if(!reviewList.length){
    reviewIndex=0;followReviewDraft();$('#reviewCounter').textContent='0 / 0';
    const scope=reviewWeek==='*'?'当前筛选':'该周';
    $('#reviewTitle').textContent=scope+(reviewQueueMode==='published'?'暂无已发布草稿':reviewQueueMode==='pending'?'暂无待审草稿':'暂无已审阅草稿');
    $('#reviewReplyCategory').hidden=true;
    $('#reviewOpenOriginal').removeAttribute('href');$('#reviewPanes').hidden=true;$('#reviewEmpty').hidden=false;
    $('#reviewEmpty strong').textContent=$('#reviewTitle').textContent+(reviewWeek==='*'?'':'，可切换到全部评审期查看');
    reviewStatus('');reviewControls();return;
  }
  $('#reviewPanes').hidden=false;$('#reviewEmpty').hidden=true;
  reviewIndex=Math.max(0,Math.min(reviewIndex,reviewList.length-1));
  const d=reviewList[reviewIndex];
  followReviewDraft();
  $('#reviewCounter').textContent=`${reviewIndex+1} / ${reviewList.length}`;
  const category=REVIEW_TOPIC_BUCKET_LABELS[d.topic_bucket]||'';
  $('#reviewReplyCategory').hidden=!category;
  $('#reviewReplyCategory').textContent=category;
  const displayTitle=replyDisplayTitle(d.title);
  if(displayTitle!==d.title)$('#reviewTitle').title=d.title;
  $('#reviewTitle').textContent=`${displayTitle||'(无标题)'} · 回复 #${d.reply_number||d.id} · 模板 ${d.template||'无'}`;
  $('#reviewOpenOriginal').href=/^\d+$/.test(d.topic_id)?`https://talk.nervos.org/t/${d.topic_id}`:'#';
  reviewStatus('正在加载草稿…');reviewControls();
  try{
    const v=await api(`/api/drafts/item?id=${d.id}&proposal=0`);
    if(ticket!==reviewTicket||!currentSession()||!sameReviewItem(d,reviewList[reviewIndex]))return;
    if(expectedRound!=null&&expectedRound!==v.round_number)throw new Error('核稿轮次已变化，请更新待办。');
    if(!sameReviewItem(d,v)||v.viewer_status!==reviewQueueMode)throw new Error('草稿或审阅状态已变化，请重新打开核对。');
    applyReviewDocument(v);renderReviewMeetings(v);reviewStatus('');loadReviewProposal();
  }catch(e){if(ticket===reviewTicket&&currentSession())reviewStatus('加载失败：'+e.message)}
  finally{if(ticket===reviewTicket)reviewControls()}
}
async function persistReviewEdit(){
  if(!reviewDirty())return;
  const draft=reviewDocument;
  if(draft.approvals?.length&&!confirm('修改正文会清除当前版本的全部同意表态，保留已完成的审阅记录。确认保存修改？'))
    throw new Error('已取消保存，正文修改仍保留在编辑器中。');
  const edit={id:draft.id,revision:draft.revision,content:reviewEditor().value};
  const save=body=>api('/api/drafts/edit',{method:'POST',body:JSON.stringify(body)});
  let updated;
  try{
    updated=await save(edit);
  }catch(error){
    if(!error.manualSave||error.status!==400)throw error;
    if(draft!==reviewDocument||edit.content!==reviewEditor().value)throw new Error('编辑内容已变化，请重新保存。');
    if(!confirm('按人工全文保存？\n\n'+error.manualSave+'\n\n确认后将原样保存编辑框中的全文。'))
      throw new Error('已取消保存，正文修改仍保留在编辑器中。');
    updated=await save({...edit,manual_full_text:true,round_token:draft.round_token,decision_stamp:draft.decision_stamp});
  }
  if(draft!==reviewDocument)throw new Error('草稿页面已切换，请重新打开核对保存结果。');
  applyReviewDocument(updated);
  reviewStatus(updated.basis?.manual_full_text?'人工全文已保存，原决议未变':'修改已保存');
}
async function saveReviewEdit(){
  if(!reviewDirty()||reviewBusy)return;
  reviewBusy=true;reviewControls();
  try{await persistReviewEdit()}catch(e){reviewStatus(e.message)}
  finally{reviewBusy=false;reviewControls()}
}
$('#reviewSave').onclick=saveReviewEdit;
$('#reviewCopyDraft').onclick=async()=>{
  if(reviewQueueMode!=='reviewed'||reviewBusy||!reviewDocument?.draft_content?.trim())return;
  try{
    const draft=reviewDocument;
    const fresh=await api('/api/drafts/item?id='+draft.id+'&proposal=0');
    if(reviewDocument!==draft||reviewBusy)return;
    if(fresh.revision!==draft.revision||fresh.viewer_status!=='reviewed')return toast('草稿或审阅状态已改变，请重新打开。',true);
    applyReviewDocument(fresh);
    if(fresh.record_alerts?.length)return toast(fresh.record_alerts.join(' · ')+'。请核对最新决议并提交新一轮。',true);
    const warnings=[...(fresh.record_notices||[])];
    if(fresh.modified||fresh.comments.some(reviewCommentOpen))warnings.push('有修改或待处理批注');
    if(fresh.my_review?.automatic)warnings.push('个人审阅已到期，未主动确认');
    if(fresh.publish_stage==='待委员审阅')warnings.push('尚无委员完成审阅或明确同意');
    if(fresh.publication_candidates&&fresh.publication_candidates!=='[]')warnings.push('论坛已有疑似回复，请先检查，避免重复发帖');
    if(warnings.length&&!confirm(warnings.join('\n')+'\n已核对以上情况，仍要复制正文吗？'))return;
    await navigator.clipboard.writeText(fresh.draft_content);
    toast('已复制草稿');
  }catch(err){
    toast('核对或复制失败，请重新打开草稿。'+err.message,true);
  }
};
$('#reviewEditMode').onclick=()=>setReviewEditing(!reviewEditing);
reviewEditor().addEventListener('input',()=>{reviewStatus(reviewDirty()?'有未保存的修改':'');reviewControls()});
reviewEditor().addEventListener('select',reviewControls);
document.addEventListener('selectionchange',()=>{
  if(reviewDocument&&$('#view-review').classList.contains('active'))reviewControls();
});
document.addEventListener('copy',event=>{
  if(reviewEditing||$('#reviewApplyDialog').open||$('#reviewCommentDialog').open||!event.clipboardData||!$('#view-review').classList.contains('active'))return;
  const [start,end]=reviewSelectedRange();
  if(start===end)return;
  event.clipboardData.setData('text/plain',reviewEditor().value.slice(start,end));event.preventDefault();
});
$('#reviewCommentsToggle').onclick=()=>{
  const pane=$('#reviewCommentsPane');pane.hidden=!pane.hidden;
  $('#reviewCommentsToggle').setAttribute('aria-expanded',String(!pane.hidden));
};
function updateReviewCommentKind(){
  const mode=reviewCommentKinds[$('#reviewCommentKind').value];
  $('#reviewCommentLabel').textContent=mode.field;
  $('#reviewCommentHint').textContent=mode.hint;
  $('#reviewCommentError').textContent='';
}
$('#reviewCommentKind').onchange=updateReviewCommentKind;
let reviewCommentOrigin=null;
function showReviewCommentDialog(kind){
  reviewCommentOrigin=reviewDocument;
  $('#reviewCommentKind').value=kind;
  updateReviewCommentKind();
  $('#reviewCommentDialog').showModal();$('#reviewCommentText').focus();
}
function openReviewCommentEditor(item){
  if(reviewBusy||item.deleted_at)return;
  if(reviewDirty())return reviewStatus('请先保存正文修改，再编辑批注。');
  reviewEditingCommentId=item.id;reviewSelection=null;
  $('#reviewCommentDialog h3').textContent='编辑批注';
  $('#reviewCommentQuote').textContent=item.quote;$('#reviewCommentText').value=item.body;
  showReviewCommentDialog(item.kind||'note');
}
$('#reviewCommentAdd').onpointerdown=event=>{if(!reviewEditing&&event.button===0)event.preventDefault()};
$('#reviewCommentAdd').onclick=()=>{
  if(reviewEditor().readOnly)return;
  const editor=reviewEditor(),text=editor.value;
  const {start,end,quote}=reviewSelectionPoints(text,...reviewSelectedRange());
  if(!quote.trim())return reviewStatus('请先选中要批注的正文。');
  if(end-start>100000)return reviewStatus('请选中不超过 100,000 字符的正文。');
  reviewEditingCommentId=null;
  reviewSelection={start,end};
  $('#reviewCommentDialog h3').textContent='添加批注';
  $('#reviewCommentQuote').textContent=quote;$('#reviewCommentText').value='';
  showReviewCommentDialog('rewrite');
};
$('#reviewCommentCancel').onclick=()=>{reviewEditingCommentId=null;$('#reviewCommentDialog').close()};
$('#reviewCommentDialog').oncancel=e=>{if(reviewBusy)e.preventDefault();else reviewEditingCommentId=null};
$('#reviewCommentForm').onsubmit=async event=>{
  event.preventDefault();
  if(!reviewDocument||reviewBusy||(!reviewEditingCommentId&&!reviewSelection))return;
  if(reviewDocument!==reviewCommentOrigin){
    $('#reviewCommentError').textContent='草稿页面已变化，请先复制批注内容，再重新打开核对。';
    return;
  }
  const kind=$('#reviewCommentKind').value,submit=event.currentTarget.querySelector('[type=submit]');
  let body;
  try{body=commentText(kind,$('#reviewCommentText').value)}
  catch(e){$('#reviewCommentError').textContent=e.message;return}
  const withdraw=Boolean(reviewDocument.my_approval);
  if(withdraw&&!reviewDirty()&&!confirm('你已勾选「同意草稿」。保存这条批注将同时撤回你的同意，不会完成审阅。继续保存？'))return;
  reviewBusy=true;submit.disabled=$('#reviewCommentText').disabled=$('#reviewCommentKind').disabled=$('#reviewCommentCancel').disabled=true;reviewControls();
  try{
    const selectedText=reviewEditor().value;
    // Saving text first would replace the original comment's version with a newer one.
    if(!reviewEditingCommentId)await persistReviewEdit();
    const d=reviewDocument,commentId=reviewEditingCommentId;
    if(!commentId&&selectedText!==d.draft_content)
      throw new Error('保存时已清理正文中的内部标记，请重新选择批注位置。');
    const path=commentId?'/api/drafts/comment/update':'/api/drafts/comment';
    const payload=commentId?{id:d.id,revision:d.revision,round_token:d.round_token,comment_id:commentId,body}:
      {id:d.id,revision:d.revision,...reviewSelection,body};
    payload.withdraw=withdraw;payload.kind=kind;
    applyReviewDocument(await api(path,{method:'POST',body:JSON.stringify(payload)}));
    reviewEditingCommentId=null;$('#reviewCommentDialog').close();
    if($('#reviewCommentsPane').hidden)$('#reviewCommentsToggle').click();
    refreshRecords('review');reviewStatus('批注已保存');
  }catch(e){$('#reviewCommentError').textContent=e.message}
  finally{reviewBusy=false;submit.disabled=$('#reviewCommentText').disabled=$('#reviewCommentKind').disabled=$('#reviewCommentCancel').disabled=false;reviewControls()}
};
async function deleteReviewComment(item){
  if(reviewDirty())return reviewStatus('请先保存正文修改，再删除批注。');
  if(!reviewDocument||reviewBusy||!confirm('确定删除这条批注？删除人和时间将保留在审计记录中。'))return;
  reviewBusy=true;reviewControls();
  try{
    const d=reviewDocument;
    applyReviewDocument(await api('/api/drafts/comment/delete',{method:'POST',body:JSON.stringify({
      id:d.id,revision:d.revision,round_token:d.round_token,comment_id:item.id
    })}));
    refreshRecords('review');reviewStatus('批注已删除，审计记录已保留');
  }catch(e){reviewStatus(e.message)}
  finally{reviewBusy=false;reviewControls()}
}
function setReviewMode(mode){reviewMode=mode;const show={all:{p:1,d:1,m:1},proposal:{p:1,d:1,m:0},meeting:{p:0,d:1,m:1},draft:{p:0,d:1,m:0}}[mode]||{p:1,d:1,m:1};const pp=$('#reviewPaneProposal'),pd=$('#reviewPaneDraft'),pm=$('#reviewPaneMeeting');if(pp)pp.hidden=!show.p;if(pd)pd.hidden=!show.d;if(pm)pm.hidden=!show.m;const panes=$('#reviewPanes');if(panes)panes.className=`review-panes mode-${mode}`;$$('#reviewModeGroup [data-review-mode]').forEach(b=>b.classList.toggle('active',b.dataset.reviewMode===mode));loadReviewProposal()}
$$('#reviewModeGroup [data-review-mode]').forEach(b=>b.onclick=()=>setReviewMode(b.dataset.reviewMode));
function reviewMinutesText(d){
  // The draft's saved basis takes precedence over subsequent edits to the weekly record.
  const sources=reviewMeetingSources(d.basis||{});
  if(sources.length)return ['起草时的记录',...sources.map(s=>[s.label,s.text].filter(Boolean).join('\n'))].join('\n\n');
  const week=d.reply_week||reviewWeekKey(d.created_at);
  const row=week&&recordFor(d.topic_id,week);
  if(!row)return '';
  const decisions=row.formal?.length?row.formal:[row.weekly_resolution].filter(Boolean);
  const lines=[
    ...decisions.map(r=>[r.date,r.outcome||r.decision,r.budget,r.note].filter(Boolean).join(' · ')),
    ...(row.opinions||[]).map(describeCommitteeOpinion)
  ];
  return lines.length?['同周评审记录 · '+reviewWeekLabel(week),...lines].join('\n\n'):'';
}
function renderReviewMeetings(d){
  const box=$('#reviewMeeting'),archive=$('#reviewArchive'),sel=$('#reviewMeetingSel');
  archive.hidden=true;archive.open=false;sel.replaceChildren();
  $('#reviewTranscript').textContent='';
  box.textContent='';
  if(!d)return;
  const text=reviewMinutesText(d);
  box.textContent=text||'这份草稿暂无对应的决议或委员意见。';
  box.classList.toggle('muted',!text);
  const meetings=(state.meetings||[]).filter(m=>m.transcript?.trim());
  if(!meetings.length)return;
  archive.hidden=false;
  sel.add(new Option('选择历史会议',''));
  for(const [index,m] of meetings.entries()){
    let linked=false;
    try{linked=!!m.talk_topic_url&&normalizeManualTopic(m.talk_topic_url)===TALK_ORIGIN+'/t/'+d.topic_id}
    catch{} // Older free-text references may not be Talk URLs.
    sel.add(new Option([m.date,m.title||'未命名',linked?'关联本帖':''].filter(Boolean).join(' · '),index));
    if((linked&&!sel.value)||(d.basis?.meeting_id&&String(m.id)===String(d.basis.meeting_id)))sel.value=String(index);
  }
  const filter=$('#reviewFilterToggle'),kw=$('#reviewFilterKw'),count=$('#reviewFilterCount');
  kw.value='';
  const show=()=>{
    const full=meetings[sel.value]?.transcript.trim()||'';
    const terms=(kw.value.trim()||d.title||'').toLowerCase().split(/[\s,，、|·]+/).filter(t=>t.length>=2);
    const all=full?full.split(/\n\n+/):[];
    const matches=filter.checked&&terms.length?all.filter(p=>terms.some(t=>p.toLowerCase().includes(t))):all;
    $('#reviewTranscript').textContent=full?(matches.join('\n\n')||'没有匹配段落，可取消「只看本项目」或修改关键词。'):'';
    count.textContent=full?'显示 '+matches.length+' / '+all.length+' 段':'';
  };
  sel.onchange=filter.onchange=kw.oninput=show;
  show();
}

function renderManualProjectOptions(){const sel=$('#manualDraftProject');if(!sel)return;const cur=sel.value;sel.innerHTML='<option value="">手动输入 URL</option>'+draftProjects().map(p=>`<option value="${esc(p.url)}">${esc(p.labels.map(x=>`[${x}]`).join(' '))} #${esc(String(p.id))} ${esc(p.title)}</option>`).join('');if(cur)sel.value=cur}
function renderManualImportMeetings(){
  const sel=$('#manualImportMeeting');if(!sel)return;
  const meetings=(state.meetings||[]).slice().sort((a,b)=>String(b.date||'').localeCompare(String(a.date||'')));
  sel.innerHTML='<option value="">不关联会议（手动补链接）</option>'+meetings.map(m=>`<option value="${esc(m.id)}">${esc(m.date||'')} · ${esc(m.title||'未命名会议')}</option>`).join('');
  sel.value=String(meetings[0]?.id||'');
}

function normalizeManualTopic(value){
  const raw=String(value??'').trim();
  if(!raw)throw new Error('缺少帖子链接');
  let match=raw.match(/^(?:https:\/\/talk\.nervos\.org)?\/t\/(?:[^/?#]*[^0-9/?#][^/?#]*\/)?(\d+)(?:\/\d+)?\/?(?:[?#].*)?$/i);
  if(!match)match=raw.match(/^(\d+)\/?$/);
  if(match)return `https://talk.nervos.org/t/${match[1]}`;
  if(/^http:\/\//i.test(raw))throw new Error('帖子链接必须使用 HTTPS');
  if(/^https:\/\//i.test(raw)&&!/^https:\/\/talk\.nervos\.org(?:\/|$)/i.test(raw))throw new Error('帖子链接必须属于 Nervos Talk');
  throw new Error('帖子链接缺少有效 Topic ID');
}

function validateManualImportItems(){
  const previousErrors=manualImportItems.map(item=>!!item.error);
  manualImportItems.forEach(item=>{
    if(item.draft_id)return;
    item.error='';
    try{item.topic_url=normalizeManualTopic(item.topic_url)}catch(error){item.error=error.message}
    if(!String(item.content??'').trim())item.error=[item.error,'正文不能为空'].filter(Boolean).join('；');
  });
  const counts={};
  manualImportItems.forEach(item=>{if(/^https:\/\/talk\.nervos\.org\/t\/\d+$/.test(item.topic_url))counts[item.topic_url]=(counts[item.topic_url]||0)+1});
  manualImportItems.forEach((item,index)=>{
    if(item.draft_id)return;
    if(counts[item.topic_url]>1)item.error=[item.error,'同一批次存在重复 Topic'].filter(Boolean).join('；');
    if(item.error)item.selected=false;
    else if(previousErrors[index])item.selected=true;
  });
}

function manualDraftControls(){
  $('#manualSinglePane').hidden=manualDraftMode!=='single';
  $('#manualBatchPane').hidden=manualDraftMode!=='batch';
  $$('[data-manual-mode]').forEach(button=>{button.classList.toggle('active',button.dataset.manualMode===manualDraftMode);button.disabled=manualDraftBusy});
  ['#manualDraftProject','#manualDraftUrl','#manualDraftSource','#manualDraftTitle','#manualDraftContent','#manualImportMeeting','#manualImportRaw'].forEach(selector=>{$(selector).disabled=manualDraftBusy});
  $('#manualImportParse').disabled=manualDraftBusy||!$('#manualImportRaw').value.trim();
  $('#manualDraftSave').disabled=manualDraftBusy;
  $('#manualDraftCancel').disabled=manualDraftBusy;
  $('#manualImportSave').disabled=manualDraftBusy||!manualImportItems.some(item=>item.selected&&!item.draft_id);
  $('#manualImportRows').querySelectorAll('input,textarea,select').forEach(control=>{
    const item=manualImportItems[Number(control.dataset.index)];
    control.disabled=manualDraftBusy||!item||!!item.draft_id||(control.type==='checkbox'&&!!item.error);
  });
  const valid=manualImportItems.filter(item=>!item.error).length;
  const selected=manualImportItems.filter(item=>item.selected&&!item.draft_id).length;
  const saved=manualImportItems.filter(item=>item.draft_id).length;
  $('#manualImportSummary').textContent=manualImportItems.length?`共 ${manualImportItems.length} 条 · 有效 ${valid} 条 · 已选 ${selected} 条 · 已保存 ${saved} 条`:'';
}

function setManualDraftMode(mode){
  if(manualDraftBusy||!['single','batch'].includes(mode))return;
  manualDraftMode=mode;manualDraftControls();
}

function renderManualImport(){
  const container=$('#manualImportRows');container.replaceChildren();
  if(!manualImportItems.length){const hint=document.createElement('p');hint.className='muted';hint.textContent='解析后将在这里显示可编辑预览。';container.append(hint)}
  manualImportItems.forEach((item,index)=>{
    const row=document.createElement('article');row.className=`manual-import-row${item.error?' has-error':''}${item.draft_id?' is-saved':''}`;
    const head=document.createElement('div');head.className='manual-import-row-head';
    const checkbox=document.createElement('input');checkbox.type='checkbox';checkbox.className='check';checkbox.dataset.index=index;checkbox.checked=!!item.selected;checkbox.disabled=manualDraftBusy||!!item.error||!!item.draft_id;
    checkbox.onchange=()=>{item.selected=checkbox.checked;manualDraftControls()};
    const heading=document.createElement('strong');heading.textContent=`草稿 ${index+1}`;head.append(checkbox,heading);
    if(item.draft_id){const success=document.createElement('span');success.className='manual-import-success';success.textContent=`已保存 · ID ${item.draft_id}`;head.append(success)}
    const titleLabel=document.createElement('label');titleLabel.append(document.createTextNode('标题（可选）'));
    const titleInput=document.createElement('input');titleInput.dataset.index=index;titleInput.value=item.title;titleInput.disabled=manualDraftBusy||!!item.draft_id;
    titleInput.oninput=()=>{item.title=titleInput.value};titleInput.onchange=()=>{validateManualImportItems();renderManualImport()};titleLabel.append(titleInput);
    const urlLabel=document.createElement('label');urlLabel.append(document.createTextNode('帖子链接'));
    const urlInput=document.createElement('input');urlInput.dataset.index=index;urlInput.value=item.topic_url;urlInput.disabled=manualDraftBusy||!!item.draft_id;
    urlInput.oninput=()=>{item.topic_url=urlInput.value};urlInput.onchange=()=>{validateManualImportItems();renderManualImport()};urlLabel.append(urlInput);
    const bodyLabel=document.createElement('label');bodyLabel.append(document.createTextNode('回复正文'));
    const bodyInput=document.createElement('textarea');bodyInput.dataset.index=index;bodyInput.value=item.content;bodyInput.disabled=manualDraftBusy||!!item.draft_id;
    bodyInput.oninput=()=>{item.content=bodyInput.value};bodyInput.onchange=()=>{validateManualImportItems();renderManualImport()};bodyLabel.append(bodyInput);
    const error=document.createElement('p');error.className='manual-import-error';error.textContent=item.error;error.hidden=!item.error;
    row.append(head,titleLabel,urlLabel);
    globalThis.SparkPublication?.addSource(row,item,index);
    row.append(bodyLabel,error);container.append(row);
  });
  manualDraftControls();
}

async function parseManualImport(){
  if(manualDraftBusy)return;
  const text=$('#manualImportRaw').value;
  if(!text.trim())return toast('请先粘贴需要解析的草稿',true);
  manualDraftBusy=true;$('#manualImportProgress').textContent='正在解析…';manualDraftControls();
  try{
    const result=await api('/api/drafts/parse',{method:'POST',body:JSON.stringify({text,meeting_id:$('#manualImportMeeting').value})});
    manualImportItems=(result.items||[]).map(item=>({...item,draft_id:null}));
    $('#manualImportProgress').textContent=result.valid?'解析完成，请检查并编辑预览':'未找到可直接保存的条目，请根据错误提示修正';
  }catch(error){$('#manualImportProgress').textContent=error.message;toast(error.message,true)}
  finally{manualDraftBusy=false;renderManualImport()}
}

async function saveSelectedManualImports(){
  if(manualDraftBusy)return;
  validateManualImportItems();renderManualImport();
  const total=manualImportItems.filter(item=>item.selected&&!item.draft_id).length;
  if(!total)return toast('没有可保存的所选草稿，请先修正错误并勾选',true);
  manualDraftBusy=true;let saved=0,failed=0;manualDraftControls();
  try{
    for(let i=0;i<manualImportItems.length;i++){
      const item=manualImportItems[i];
      if(item.draft_id)continue;
      if(!item.selected||item.error)continue;
      $('#manualImportProgress').textContent=`正在保存第 ${i+1} 条…（已完成 ${saved} / ${total}）`;
      try{
        if(item.sourceRequired&&item.source===undefined)throw Error('请选择原评审事项或独立草稿。');
        const result=await api('/api/drafts',{method:'POST',body:JSON.stringify({topic_url:item.topic_url,title:item.title.trim(),content:item.content.trim(),source:item.source||undefined})});
        item.draft_id=result.id;item.selected=false;item.error='';saved++;
      }catch(error){item.error=error.message;item.selected=true;failed++}
      renderManualImport();
    }
    if(saved)await refreshReviewQueues();
    $('#manualImportProgress').textContent=`已保存 ${saved} 条${failed?`；${failed} 条失败，可修正后重试`:''}`;
    if(saved)toast(`已将 ${saved} 条草稿加入审阅队列`);
  }catch(error){$('#manualImportProgress').textContent=error.message;toast(error.message,true)}
  finally{manualDraftBusy=false;renderManualImport()}
}

$('#reviewAddManual')&&($('#reviewAddManual').onclick=()=>{
  renderManualProjectOptions();renderManualImportMeetings();manualImportItems=[];$('#manualImportRaw').value='';$('#manualImportProgress').textContent='';
  globalThis.SparkPublication?.singleSource();
  setManualDraftMode('single');renderManualImport();$('#manualDraftDialog').showModal();
});
$$('[data-manual-mode]').forEach(button=>button.onclick=()=>setManualDraftMode(button.dataset.manualMode));
$('#manualImportRaw').oninput=manualDraftControls;
$('#manualImportParse').onclick=parseManualImport;
$('#manualImportSave').onclick=saveSelectedManualImports;
$('#manualDraftDialog').addEventListener('cancel',event=>{if(manualDraftBusy)event.preventDefault()});
let manualTopicUrl='';
function chooseManualTopic(url){
  const field=$('#manualDraftUrl'),select=$('#manualDraftProject');
  if(manualTopicUrl&&draftTopicKey(url)!==draftTopicKey(manualTopicUrl)&&
      ($('#manualDraftContent').value||$('#manualDraftTitle').value)){
    if(confirm('切换项目会清空手工草稿的标题和正文。确认切换？')){
      $('#manualDraftTitle').value='';$('#manualDraftContent').value='';
    }else url=manualTopicUrl;
  }
  field.value=manualTopicUrl=url;
  select.value=[...select.options].find(option=>draftTopicKey(option.value)===draftTopicKey(url))?.value||'';
  globalThis.SparkPublication?.singleSource();
}
$('#manualDraftProject').onchange=event=>chooseManualTopic(event.target.value);
$('#manualDraftUrl').onchange=event=>chooseManualTopic(event.target.value);
$('#manualDraftDialog').addEventListener('close',()=>{
  if($('#manualDraftDialog').open)return;
  manualTopicUrl='';
  for(const id of ['manualDraftUrl','manualDraftTitle','manualDraftContent','manualDraftProject','manualImportRaw'])$('#'+id).value='';
  manualImportItems=[];$('#manualImportRows').replaceChildren();
});
$('#manualDraftUrl').oninput=()=>globalThis.SparkPublication?.singleSource();
$('#manualDraftCancel')&&($('#manualDraftCancel').onclick=()=>{if(!manualDraftBusy)$('#manualDraftDialog').close()});
$('#manualDraftSave')&&($('#manualDraftSave').onclick=async()=>{
  if(!mayLeaveReview()||manualDraftBusy)return;
  const url=$('#manualDraftUrl').value.trim(),content=$('#manualDraftContent').value.trim();
  if(!url||!content)return toast('请填写帖子链接和草稿内容',true);
  const before=viewRevision,owner=state.session,entry=reviewTicket;
  manualDraftBusy=true;manualDraftControls();
  try{
    const source=globalThis.SparkPublication?.selectedSource($('#manualDraftSource'));
    const saved=await api('/api/drafts',{method:'POST',body:JSON.stringify({topic_url:url,title:$('#manualDraftTitle').value.trim(),content,source})});
    if(owner!==state.session||before!==viewRevision||entry!==reviewTicket||!$('#manualDraftDialog').open||
       $('#manualDraftUrl').value.trim()!==url||$('#manualDraftContent').value.trim()!==content){
      toast('已保存到原审阅队列，当前页面保持不变。');return
    }
    $('#manualDraftDialog').close();$('#manualDraftUrl').value='';$('#manualDraftTitle').value='';$('#manualDraftProject').value='';$('#manualDraftContent').value='';
    toast('已加入审阅队列');
    if(!await refreshReviewQueues({opening:true,advance:true})||before!==viewRevision||owner!==state.session)return;
    reviewWeek=source?.week||'*';reviewCategory='';
    if(switchView('review')){setReviewMode('draft');await selectReviewQueue('pending',0,saved.id)}
  }catch(e){toast(e.message,true)}
  finally{manualDraftBusy=false;manualDraftControls()}
});
async function completeReviewAction(path,payload={}){
  if(!reviewDocument||reviewBusy)return;
  reviewBusy=true;reviewControls();
  try{
    if(reviewQueueMode==='pending')await persistReviewEdit();
    const d=reviewDocument;
    const body=path==='/api/drafts/reopen'?{id:d.id,round_token:d.round_token}:{id:d.id,revision:d.revision,...payload};
    await api(path,{method:'POST',body:JSON.stringify(body)});
    if(await refreshReviewQueues({advance:true}))await showReviewItem();
  }catch(e){reviewStatus(e.message)}
  finally{reviewBusy=false;reviewControls()}
}
function reviewPublicationError(message){
  const error=$('#reviewPublicationError');
  error.textContent=message;
  error.hidden=!message;
}
async function updateReviewPublication(revoke=false){
  if(!reviewDocument||reviewBusy)return;
  if(revoke&&!confirm('撤销这份草稿的发布关联？'))return;
  const draft=reviewDocument,dialog=$('#reviewPublicationDialog');
  const url=$('#reviewPublicationUrl').value;
  reviewPublicationError('');
  reviewBusy=true;reviewControls();
  try{
    const updated=await api('/api/drafts/publication'+(revoke?'/revoke':''),{
      method:'POST',body:JSON.stringify({id:draft.id,revision:draft.revision,previous_post_id:draft.published_post_id??null,url})
    });
    dialog.close();
    applyReviewDocument(updated);
    if(!await refreshReviewQueues({advance:true}))return;
    reviewBusy=false;
    reviewCategory='';
    const destination=updated.viewer_status;
    $('#publishedWeek').value='';
    if(await selectReviewQueue(destination,0,draft.id))toast(revoke?'已撤销发布关联':'已关联论坛楼层');
  }catch(error){
    if(dialog.open)reviewPublicationError(error.message);
    else toast('楼层关联已保存，刷新队列失败：'+error.message,true);
  }finally{reviewBusy=false;reviewControls()}
}
$('#reviewPublicationOpen').onclick=()=>{
  if($('#reviewPublicationOpen').disabled||$('#reviewPublicationOpen').hidden)return;
  reviewPublicationError('');
  $('#reviewPublicationUrl').value=reviewDocument.published_url||'';
  $('#reviewPublicationDialog').showModal();
};
$('#reviewPublicationForm').onsubmit=event=>{event.preventDefault();updateReviewPublication()};
$('#reviewPublicationRevoke').onclick=()=>updateReviewPublication(true);
$('#reviewPublicationCancel').onclick=()=>$('#reviewPublicationDialog').close();
$('#reviewPublicationDialog').oncancel=event=>{if(reviewBusy)event.preventDefault()};
function markReviewed(){
  completeReviewAction(reviewQueueMode==='pending'?'/api/drafts/reviewed':'/api/drafts/reopen');
}
async function toggleReviewApproval(){
  const input=$('#reviewApprove'),d=reviewDocument,approved=input.checked;
  input.checked=Boolean(d?.my_approval);
  if(!d||reviewBusy||d.viewer_status==='published')return;
  if(reviewDirty())return alert('正文尚未保存。请先保存或放弃修改，再确认是否同意该版本。');
  const {open}=reviewProgress(d);
  const prompt=approved?[
    '确认同意「'+d.title+'」回复 #'+(d.reply_number||d.id)+' 的当前措辞？',
    open?'本轮仍有 '+open+' 条未处理批注，请核实这些意见是否影响正式回复。':'',
    ...(d.record_alerts||[]),d.modified?'正文已经修改，请确认已核对最新版本。':'',
    '此操作仅记录表态，不会完成审阅或切换草稿。'
  ].filter(Boolean).join('\n\n'):'撤回对当前版本的同意？审阅进度保持不变。';
  if(!confirm(prompt))return;
  reviewBusy=true;reviewControls();
  try{
    const next=await api('/api/drafts/approve',{method:'POST',body:JSON.stringify({
      id:d.id,revision:d.revision,round_token:d.round_token,approved
    })});
    if(reviewDocument?.id!==d.id)return;
    applyReviewDocument(next);
    reviewStatus(approved?'已同意当前措辞 · 审阅进度未变':'已撤回同意 · 审阅进度未变');
  }catch(e){reviewStatus(e.message);alert(e.message)}
  finally{reviewBusy=false;reviewControls()}
}
function endorseReview(targetUsername){completeReviewAction('/api/drafts/endorse',{target_username:targetUsername})}
function stepReview(delta){
  const next=reviewIndex+delta;
  if(next>=0&&next<reviewList.length&&mayLeaveReview()){reviewIndex=next;showReviewItem()}
}
function canManageDraftTrash(){
  return ['operator','approver','administrator'].includes(state.session?.role);
}
function canDeleteReviewDraft(){
  return !!reviewDocument&&!reviewDocument.published_post_id&&reviewQueueMode!=='published'&&canManageDraftTrash();
}
async function deleteReviewDraft(){
  if(reviewBusy||!canDeleteReviewDraft())return;
  const draft=reviewDocument;
  const warn=message=>{reviewStatus(message);toast(message,true)};
  if(!draft.round_token)return warn('缺少草稿版本。请先复制未保存的修改，再刷新工作台核对。');
  const comments=(draft.comments||[]).filter(c=>!c.deleted_at).length,approvals=draft.approvals?.length||0;
  const warning=[
    `确定将「${draft.title||'(无标题)'}」回复 #${draft.reply_number||draft.id} 移入草稿回收站？`,
    `本轮有 ${comments} 条批注，${approvals} 人已同意当前措辞。`,
    '将从所有成员的待审和已审阅队列中移除。可在回收站恢复正文、历史版本、批注和审阅记录。',
    reviewDirty()?'当前未保存的修改不会保存。':''
  ].filter(Boolean).join('\n\n');
  if(!confirm(warning))return;
  const uncertain='无法确认操作结果，草稿可能已移入回收站。请先复制未保存的修改，再刷新工作台核对。';
  reviewBusy=true;reviewControls();
  let archived=false;
  try{
    const result=await api(`/api/drafts/${draft.id}`,{method:'DELETE',headers:{'If-Match':JSON.stringify(draft.round_token)}});
    if(result?.ok!==true)return warn(uncertain);
    archived=true;
    if(await refreshReviewQueues({advance:true}))await showReviewItem();
    toast('已移入草稿回收站，可在审阅队列顶部恢复');
  }catch(e){
    if(archived)warn('已移入回收站，队列刷新失败。'+e.message);
    else if(e instanceof TypeError||e.name==='AbortError'||e.status===408||e.status>=500)warn(uncertain);
    else warn('未移入回收站。'+e.message);
  }finally{reviewBusy=false;reviewControls()}
}
async function restoreReviewDraft(item){
  if(reviewBusy||!confirm(`恢复「${item.title||'#'+item.topic_id}」回复 #${item.reply_number} 到所有成员的审阅队列？`))return;
  const dialog=$('#draftTrash'),status=$('#draftTrashStatus');
  reviewBusy=true;reviewControls();
  $('#draftTrashClose').disabled=true;
  status.textContent='正在恢复…';
  try{
    const restored=await api('/api/drafts/restore',{method:'POST',body:JSON.stringify({id:item.draft_id,archive_id:item.archive_id})});
    dialog.close();
    if(!await refreshReviewQueues({advance:true}))return;
    reviewWeek=item.reply_week;reviewCategory='';
    reviewBusy=false;
    const selected=await selectReviewQueue(restored.viewer_status,0,restored.id);
    toast(selected?'已恢复草稿和审阅记录':'已恢复。当前会议筛选未包含此草稿。');
  }catch(e){
    if(dialog.open)status.textContent=e.message;
    else toast('已恢复草稿，刷新队列失败。'+e.message,true);
  }finally{reviewBusy=false;$('#draftTrashClose').disabled=false;reviewControls()}
}
$('#draftTrashOpen').onclick=async()=>{
  if(reviewBusy)return;
  if(reviewDirty())return reviewStatus('请先保存或放弃当前正文的修改，再打开回收站。');
  const dialog=$('#draftTrash'),status=$('#draftTrashStatus'),list=$('#draftTrashList');
  list.replaceChildren();status.textContent='正在读取回收站…';dialog.showModal();
  try{
    const {items}=await api('/api/drafts/archive');
    if(!dialog.open)return;
    status.textContent=items.length?'共 '+items.length+' 份草稿':'回收站为空';
    for(const item of items){
      const row=document.createElement('div'),title=document.createElement('strong'),info=document.createElement('p'),button=document.createElement('button');
      row.className='card';title.textContent=`#${item.topic_id} ${item.title} · 回复 #${item.reply_number}`;
      info.textContent=`${item.reply_week} 周 · ${item.archived_by} 于 ${fmtDate(item.archived_at)} 移入`;
      button.type='button';button.textContent='恢复草稿';button.onclick=()=>restoreReviewDraft(item);
      row.append(title,info,button);list.append(row);
    }
  }catch(e){status.textContent=e.message}
};
$('#draftTrashClose').onclick=()=>$('#draftTrash').close();
$('#draftTrash').oncancel=e=>{if(reviewBusy)e.preventDefault()};
function closeReview(){
  if(!mayLeaveReview())return;
  reviewDocument=null;reviewTicket++;SparkEdits.sync();switchView('draft');
}
$('#openReviewQueue')&&($('#openReviewQueue').onclick=openReviewQueue);$('#openReviewQueue2')&&($('#openReviewQueue2').onclick=openReviewQueue);
$('#reviewPrev').onclick=()=>stepReview(-1);
$('#reviewWeekPrev').onclick=()=>stepReviewWeek(1);
$('#reviewWeekNext').onclick=()=>stepReviewWeek(-1);
$('#reviewWeek').onchange=event=>{
  if(!mayLeaveReview()){event.target.value=reviewWeek;return}
  reviewWeek=event.target.value;applyReviewWeekFilter();reviewIndex=0;showReviewItem();
};
$('#reviewCategory').onchange=event=>{
  if(!mayLeaveReview()){event.target.value=reviewCategory;return}
  reviewCategory=event.target.value;applyReviewWeekFilter();reviewIndex=0;showReviewItem();
};
$('#reviewNext').onclick=()=>stepReview(1);
$('#reviewMark').onclick=markReviewed;
$('#reviewApprove').onchange=toggleReviewApproval;
$('#reviewDelete').onclick=deleteReviewDraft;
$$('[data-review-queue]').forEach(button=>button.onclick=()=>selectReviewQueue(button.dataset.reviewQueue));
$('#reviewClose').onclick=closeReview;
// The editor owns its text and revision. Only a boolean crosses the extension
// boundary. Only OpinionDrafts may back up private input in this tab's session storage.
const SparkEdits=window.SparkEdits=(()=>{
  const dialogs=new Map();
  const cancelButtons=[
    '#reviewCommentCancel','#reviewApplyCancel','#reviewPublicationCancel','#manualDraftCancel',
    '#cancelImportMeeting','#approvalCancel','#fundingCancel','.wm-cancel','.live-cancel',
    '[command="close"]','button[value="cancel"]','[data-discard-edit]'
  ].join(',');
  const value=field=>field.matches('[type=checkbox],[type=radio]')?field.checked:field.value;
  const draft=()=>Boolean($('#draftSupplement').value||$('#draftOutput').value);
  function dialogDirty(box){
    const edit=dialogs.get(box);
    if(!edit||!box.open)return false;
    if(box.id==='trackingFunding')return !!fundingEditor?.dirty;
    if(edit.staged)return true;
    for(const field of edit.touched){
      if(box.contains(field)&&value(field)!==edit.initial.get(field))return true;
    }
    return false;
  }
  function hasUnsaved(inTab=false){
    const opinion=!OpinionDrafts.stored()||(!inTab&&meetingOpinionEdits.size);
    return Boolean(globalThis.SparkMinutes?.hasEdits?.()||opinion||reviewDirty()||
      reviewBusy||draft()||notionEdited()||globalThis.SparkVoice?.busy?.()||[...dialogs.keys()].some(dialogDirty));
  }
  function sync(){
    const dirty=hasUnsaved();
    const root=document.documentElement;
    if(dirty){
      if(root.dataset.sparkUnsaved!=='1')root.dataset.sparkUnsaved='1';
    }else delete root.dataset.sparkUnsaved;
    $('#discardDraftInput').hidden=!draft();
    return dirty;
  }
  function begin(box){
    const initial=new Map();
    for(const field of box.querySelectorAll('textarea,select,input:not([type=password])'))initial.set(field,value(field));
    dialogs.set(box,{initial,touched:new Set(),staged:false});
  }
  function resetDialog(box){
    if(box.open){begin(box);sync()}
  }
  function stage(box){
    const edit=dialogs.get(box);
    if(edit){edit.staged=true;sync()}
  }
  function watch(doc){
    // Also covers dynamically created decision dialogs and the floating project window.
    const tracked='dialog:is(.wm-dialog,.live-dialog,#trackingDetail,#trackingConfirm,#agreementConfirm,'+
      '#trackingFunding,#taskDialog,#approvalDialog,#firstPaymentDialog,#importTrackingDialog,#importMeetingDialog,'+
      '#reviewCommentDialog,#reviewApplyDialog,#reviewPublicationDialog,#manualDraftDialog)';
    doc.addEventListener('beforetoggle',event=>{
      const box=event.target;
      if(!box.matches(tracked))return;
      if(event.newState==='open')begin(box);
      else{dialogs.delete(box);sync()}
    },true);
    doc.addEventListener('focusin',event=>{
      const box=event.target.closest(tracked);
      if(box?.open&&!dialogs.has(box))begin(box);
    });
    doc.addEventListener('close',event=>{
      if(!event.target.open&&dialogs.delete(event.target))sync();
    },true);
    function onInput(event){
      const field=event.target,box=field.closest('dialog');
      if(box&&field.matches('input,select,textarea'))dialogs.get(box)?.touched.add(field);
      sync();
    }
    doc.addEventListener('input',onInput);
    doc.addEventListener('change',onInput);
    function leave(event){
      if(event.type==='click'&&!event.target.closest(cancelButtons))return;
      const box=event.target.closest('dialog');
      if(box?.dataset.autosave){
        if(event.type==='cancel'||!dialogDirty(box))return;
        if(!doc.defaultView.confirm('丢弃本项未提交的草稿？')){event.preventDefault();event.stopImmediatePropagation()}
        return;
      }
      if(!dialogDirty(box))return;
      if(!doc.defaultView.confirm('窗口中有未保存的修改。放弃修改并关闭？')){
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    }
    doc.addEventListener('cancel',leave,true);
    doc.addEventListener('click',leave,true);
    if(doc!==document){
      doc.defaultView.addEventListener('beforeunload',event=>{
        if([...dialogs.keys()].some(box=>box.ownerDocument===doc&&dialogDirty(box))){
          event.preventDefault();event.returnValue='';
        }
      });
      doc.defaultView.addEventListener('pagehide',()=>{
        for(const box of dialogs.keys())if(box.ownerDocument===doc)dialogs.delete(box);
        sync();
      },{once:true});
    }
  }
  watch(document);
  return {hasUnsaved,sync,watch,draft,stage,dialogDirty,resetDialog};
})();
let leavingWorkbench=false;
window.addEventListener('beforeunload',event=>{
  if(!leavingWorkbench&&(SparkEdits.hasUnsaved()||OpinionDrafts.any()||window.SparkReferences?.any())){event.preventDefault();event.returnValue=''}
});

document.addEventListener('keydown',e=>{
  if(!$('#view-review').classList.contains('active')||e.isComposing||$('#draftTrash').open||$('#reviewCommentDialog').open||$('#reviewApplyDialog').open||$('#manualDraftDialog').open||$('#reviewSharedBasisDialog').open||$('#reviewPublicationDialog').open||$('#approvalDialog').open)return;
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'){e.preventDefault();saveReviewEdit();return}
  if(e.key==='Escape'){closeReview();return}
  if(e.target.closest?.('input,textarea,select,button,a,[contenteditable]'))return;
  if(e.key==='ArrowLeft')stepReview(-1);
  else if(e.key==='ArrowRight')stepReview(1);
});
