/* One scan per service. A status read never triggers a scan or changes a draft. */
(() => {
  const el=id=>document.getElementById(id);
  const box=el('scanState'), globalButton=el('refresh'), timelineButton=el('refreshTimelinePosts');
  let pending=false, timer, generation=0, watching=false, offline=false;
  const beijing=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const time=iso=>iso&&Number.isFinite(Date.parse(iso))?beijing.format(new Date(iso)):'';
  const canScan=()=>['operator','administrator','approver'].includes(state?.session?.role);
  // Stored scan messages can predate the removal of the sync page.
  function displayStatus(value){
    return state?.config?.notion_enabled===false?
      value.replaceAll('请核对任务和同步记录','请核对待办和审计记录'):value;
  }
  // Same bounded summary for the initiating tab, other members and a later reload.
  function intakeNotices(v){
    if(!v)return [];
    const lines=[];
    if(v.error_count){
      const topics=v.error_topics.map(id=>'#'+id).join('、');
      lines.push('未完成 '+v.error_count+' 项'+(topics?' · '+topics:'')+'，请核对审计记录。');
    }
    if(v.review_count){
      const subjects=v.reviews.map(r=>'#'+r.topic_id+(r.before&&r.after?
        '（原依据第 '+r.before+' 楼，新材料第 '+r.after+' 楼）':'（原楼有变化）'));
      lines.push('已采集待复核 '+v.review_count+' 个主题 · '+subjects.join('、')+
        (v.review_count>subjects.length?' 等':'')+'。请在上会项目中核对。');
    }
    if(v.gap_count){
      const subjects=v.gaps.map(r=>'#'+r.topic_id+' 第 '+
        r.ranges.map(([a,b])=>a===b?a:a+'–'+b).join('、')+' 楼'+(r.count>r.ranges.length?'等':''));
      lines.push('公开楼层缺号 '+v.gap_count+' 个主题 · '+subjects.join('、')+
        (v.gap_count>subjects.length?' 等':'')+'。已采集全部可见帖子。');
    }
    return lines;
  }
  function render(){
    const v=state?.refresh_status;
    const guest=!state?.session||isGuest();
    const busy=pending||v?.running;
    const readOnly=!canScan();
    for(const node of [globalButton,timelineButton]){
      // After a failed initial read the main button can still retry loading.
      node.disabled=!!(busy||(readOnly&&(state?.session||node!==globalButton)));
      node.setAttribute('aria-busy',String(!!busy));
    }
    globalButton.textContent=pending||v?.running?'正在扫描…':'扫描新提案和更新';
    if(!readOnly)globalButton.title=state?.config?.notion_enabled===false?'扫描论坛并更新本地资料':'扫描论坛并准备本地任务，不向 Notion 写入';
    box.hidden=guest||(!v&&!offline&&!pending);
    if(box.hidden)return;
    const schedule=v?.schedule||{}, last=time(v?.last_success_at);
    const title=offline?'连接中断':busy?'扫描中':({partial:'部分失败',failed:'扫描失败'})[v?.last_status];
    const when=last?'论坛快照 '+last:v?.has_snapshot?'已有快照，时间未知':'暂无完整扫描记录';
    box.dataset.warning=String(!!(offline||(!busy&&title)));
    const intake=v?.last_intake;
    const review=!offline&&!busy&&intake?.review_count?'待复核 '+intake.review_count:'';
    el('scanSummary').textContent=[title,review,when].filter(Boolean).join(' · ');
    const lines=[when+'（北京时间）'];
    if(offline)lines.push('当前页面保留断线前的结果。恢复连接后请展开此处核对。');
    if(busy)lines.push('扫描进行中，完成前保留已有结果。');
    else if(v?.last_status==='failed'||v?.last_status==='partial'){
      lines.push((time(v.last_failure_at)||'最近一次')+' · '+(v.last_error||'部分步骤未完成，请核对扫描记录。'));
    }
    if(intake){
      lines.push('最近提案扫描 '+time(intake.finished_at)+' · 采集主题 '+intake.captured+
        ' · 上会材料更新 '+intake.updated,...intakeNotices(intake));
    }
    const why={busy:'正在扫描',no_client:'等待工作台网页在线',outside_hours:'当前不在扫描时段',
      cooldown:'等待下一次检查',ready:'已满足扫描条件'};
    if(schedule.reason){
      lines.push('定时扫描 · 北京时间 08:00 至 20:00 前，间隔至少 2 小时，需工作台网页在线。');
      lines.push([why[schedule.reason],time(schedule.next_eligible_at)&&'最早 '+time(schedule.next_eligible_at)].filter(Boolean).join(' · '));
    }
    lines.push('更新时间线只扫描论坛。更新跟帖只检查已知项目。');
    el('scanInfo').textContent=displayStatus(lines.join('\n'));
    if(v?.running&&!pending&&!offline)watch();
  }
  function watch(){
    watching=true;
    clearTimeout(timer);
    timer=setTimeout(check,3500);
  }
  async function check(){
    if(pending||!state?.session||isGuest())return;
    const ticket=++generation, previous=state.refresh_status?.last_success_at;
    try{
      const v=(await api('/api/refresh/status')).refresh_status;
      if(ticket!==generation||!v)return;
      const finished=watching&&!v.running;
      watching=!!v.running;
      offline=false;
      state.refresh_status=v;
      if(!v.running&&(finished||v.last_success_at!==previous))await load();
      if(finished)toast([v.last_status==='ok'?'扫描已完成，工作台已更新。':'扫描已结束，部分结果未更新。请展开论坛快照查看。',
        ...intakeNotices(v.source==='timeline'?null:v.last_intake)].join('\n'),v.last_status!=='ok');
    }catch(error){
      if(ticket===generation){
        if(error.sessionChanged)toast(error.message,true);
        else offline=true;
      }
    }finally{if(ticket===generation)render()}
  }
  function describe(v,timeline){
    const changed=v.snapshot_updated??(v.status==='ok'||!v.status);
    const headline=v.status==='busy'?'已有扫描任务，完成后自动重载。':
      !changed?(v.refresh_status?.has_snapshot?'论坛扫描未完成，保留上次完整快照。':'论坛扫描未完成，暂无可用快照。'):
      v.status==='partial'?'论坛快照已更新，部分后续操作未完成。':
      timeline?'时间线已更新，共 '+(v.timeline||[]).length+' 条。':'论坛扫描完成，共 '+(v.scanned??'—')+' 条。';
    const lines=[headline];
    if(v.status==='busy')return headline;
    if(changed&&!timeline&&Array.isArray(v.intake)){
      lines.push('采集主题 '+v.intake.length+' · 上会材料更新 '+(v.agenda_updates||[]).length+
        ' · 新项目 '+(v.new_projects||[]).length+' · 状态迁移 '+(v.transitions||[]).length);
      lines.push(...intakeNotices(v.refresh_status?.last_intake));
    }else if(changed&&!timeline){
      lines.push('新项目 '+(v.new_projects||[]).length+' · 周更 '+(v.weekly_updates||[]).length+
        ' · 状态迁移 '+(v.transitions||[]).length+' · 新任务 '+(v.auto_tasks||[]).length);
      if(state?.config?.notion_enabled!==false)lines.push('未写入 Notion。同步作业需在同步页逐项核对并确认。');
    }
    if(v.message&&v.status!=='ok')lines.push(v.message);
    if(v.errors?.length)lines.push(v.errors.slice(0,3).map(e=>typeof e==='string'?e:e.message||e.error||'请查看扫描记录').join('\n'));
    return displayStatus(lines.join('\n'));
  }
  async function run(timeline){
    if(pending||state?.refresh_status?.running)return;
    clearTimeout(timer);
    generation++;
    pending=true; offline=false; render();
    let result;
    try{
      // A failed initial read must never trigger a blind POST with an empty token.
      if(!state?.session||!csrf)await load();
      if(!canScan()||state.refresh_status?.running)return;
      if(state.config?.version&&state.config.version!==CLIENT_BUILD)
        return toast('页面与服务版本不同，请先保存编辑，再重新打开工作台。',true);
      if(!csrf?.trim())return toast('登录会话已失效，请刷新页面后重试。',true);
      result=await api(timeline?'/api/timeline/refresh':'/api/refresh',{method:'POST',body:'{}'});
      if(result.refresh_status)state.refresh_status=result.refresh_status;
      if(result.status==='busy')watch();
      else if(result.snapshot_updated!==false)await load();
      toast(describe(result,timeline),['failed','partial'].includes(result.status)||!!result.errors?.length);
    }catch(err){
      if(err.sessionChanged)return toast(err.message,true);
      offline=err instanceof TypeError;
      toast((result?'扫描已结束，重载工作台失败。':'未收到扫描结果，请先核对快照再重试。')+err.message,true);
      if(!result&&offline)watching=true;
    }finally{pending=false;render()}
  }
  box.addEventListener('toggle',()=>{if(box.open)check()});
  document.addEventListener('click',e=>{if(box.open&&!box.contains(e.target))box.open=false});
  document.addEventListener('keydown',e=>{if(e.key==='Escape')box.open=false});
  window.addEventListener('online',check);
  window.addEventListener('offline',()=>{offline=true;render()});
  window.ForumScan={run,render};
})();
