(() => {
  const byId = id => document.getElementById(id);
  const inbox = byId('aiInbox'), panel = byId('aiAccess'), dialog = byId('aiDialog');
  const call = (action, data={}) => api('/api/ai/manage', {method:'POST', body:JSON.stringify({action,...data})});
  const until = t => new Date(t*1000).toLocaleString('zh-CN',{hour12:false});
  const names = {vote:'提交表决和意见',comment:'添加批注',reviewed:'完成审阅（不表示同意）',
    approved:'同意措辞（不完成审阅）',endorsed:'附议'};
  let owner = '', busy = false;
  function add(parent, tag, text='', cls=''){
    const el=document.createElement(tag);
    el.textContent=text; el.className=cls; parent.append(el); return el;
  }
  function error(e){
    if(!dialog.open)return toast(e.message,true);
    dialog.querySelector('.aiError')?.remove();
    add(dialog,'p',e.message,'aiError').scrollIntoView({block:'nearest'});
  }
  function button(parent,text,fn,primary=false){
    const b=add(parent,'button',text,primary?'primary':'');
    b.type='button';
    b.onclick=async()=>{
      if(busy)return;
      busy=b.disabled=true;
      try{await fn()}catch(e){error(e)}finally{busy=b.disabled=false}
    };
    return b;
  }
  function open(title){
    dialog.replaceChildren();
    const h=add(dialog,'h2',title);h.id='aiTitle';h.tabIndex=-1;
    if(!dialog.open)dialog.showModal();
    dialog.scrollTop=0;h.focus();
  }
  dialog.addEventListener('close',()=>{if(!dialog.open)dialog.replaceChildren()});
  let endpoint=location.origin+'/mcp';
  const client=byId('aiClient');
  const steps={
    chatgpt:'在 ChatGPT 的「插件」点 +，选择「添加自定义 MCP 服务器」，粘贴地址并选择 OAuth。按提示登录工作台，用绑定钱包确认授权。若没有入口，请联系工作区管理员。',
    claude:'在 Claude 的 Connectors 添加自定义连接器，粘贴地址。选择 OAuth 和 Automatic registration (DCR)，在工作台用绑定钱包确认授权。',
    gemini:'将示例合并到 Gemini CLI 的 ~/.gemini/settings.json。为启动 CLI 的进程设置环境变量 SPARK_MCP_TOKEN，值为个人令牌，不加 Bearer 前缀。',
    codex:'将示例加入 Codex 的 ~/.codex/config.toml。为启动 Codex 的进程设置环境变量 SPARK_MCP_TOKEN，值为个人令牌，不加 Bearer 前缀。',
    vscode:'在 VS Code 运行「MCP: Open User Configuration」，将示例合并到用户 mcp.json。首次启动时在密码框粘贴个人令牌，不加 Bearer 前缀。',
    http:'选择 Streamable HTTP，填入上方地址。若客户端支持自定义请求头，请将「复制请求头值」的内容填入 Authorization。若已选择 Bearer 验证，只填令牌。'
  };
  function setup(){
    const kind=client.value;
    const configs={
      gemini:JSON.stringify({mcpServers:{spark:{httpUrl:endpoint,
        headers:{Authorization:'Bearer ${SPARK_MCP_TOKEN}'}}}},null,2),
      vscode:JSON.stringify({servers:{spark:{type:'http',url:endpoint,
        headers:{Authorization:'Bearer ${input:spark-token}'}}},
        inputs:[{id:'spark-token',type:'promptString',description:'Spark 个人令牌',password:true}]},null,2),
      codex:'[mcp_servers.spark]\nurl = "'+endpoint+'"\nbearer_token_env_var = "SPARK_MCP_TOKEN"'
    };
    byId('aiSteps').textContent=steps[kind];
    byId('aiTokenSetup').hidden=kind==='chatgpt'||kind==='claude';
    byId('aiConfig').textContent=configs[kind]||'';
    byId('aiExample').open=false;
    byId('aiExample').hidden=byId('aiCopyConfig').hidden=!configs[kind];
  }
  async function copySetup(id){
    const el=byId(id);
    try{
      await navigator.clipboard.writeText(el.textContent);
      toast('已复制'+(id==='aiConfig'?'配置示例，不含令牌':id==='aiPrompt'?'试用指令':'MCP 服务器地址'));
    }catch{
      if(id==='aiConfig')byId('aiExample').open=true;
      const range=document.createRange();range.selectNodeContents(el);
      const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);
      toast('已选中文本，请按 Ctrl+C 或 ⌘C 复制。');
    }
  }
  byId('aiCopyUrl').onclick=()=>copySetup('aiEndpoint');
  byId('aiCopyPrompt').onclick=()=>copySetup('aiPrompt');
  byId('aiCopyConfig').onclick=()=>copySetup('aiConfig');
  client.onchange=setup;
  function accessMode(){
    const mode=add(add(dialog,'label','访问范围'),'select');
    for(const label of ['只读','读取并准备建议'])add(mode,'option',label);
    add(dialog,'p','选择「读取并准备建议」后，建议会进入本人的「AI 待确认」。正式操作仍需在工作台逐条确认。');
    return mode;
  }
  async function consent(id){
    const req=await call('inspect',{id});
    open('授权委员会数据访问');
    add(dialog,'p','客户端自报名称 · '+req.label+'\n回调地址 · '+req.redirect,'aiText');
    add(dialog,'p',owner+' · 有效期 30 天'+(req.prepare?'':' · 只读'));
    add(dialog,'p','将向该客户端提供项目及申请人更新、委员具体意见、决议、任务摘要、部分技术参考和未发布的草稿与批注。请核对客户端及其数据处理方式。');
    const mode=req.prepare?accessMode():null;
    add(dialog,'p','仅当你刚刚在自己的客户端发起连接时才允许。');
    const row=add(dialog,'div','','aiRow');
    for(const [op,label] of [['deny','拒绝'],['consent','允许连接']]){
      button(row,label,async()=>{
        const data=op==='consent'?{id,prepare:mode?.selectedIndex===1}:{id};
        location.assign((await call(op,data)).redirect);
      },op==='consent');
    }
  }
  async function reload(){
    if(!owner)return;
    const value=await call('list');
    const n=value.pending.length;
    inbox.textContent='AI 待确认'+(n?' ('+n+')':'');inbox.classList.toggle('hasPending',n>0);
    const list=byId('aiGrants');list.replaceChildren();
    for(const g of value.grants){
      const row=add(list,'div','','aiRow');
      add(row,'span',g.label+' · '+(g.prepare?'读取并准备建议':'只读')+' · 到期 '+until(g.expires));
      button(row,'撤销',async()=>{
        if(!confirm('撤销此连接和它所有未提交的建议？'))return;
        await call('revoke',{id:g.id});await reload();
      });
    }
    if(!value.grants.length)add(list,'p','暂无有效授权');
    return value.pending;
  }
  byId('aiIssue').onclick=()=>{
    open('创建个人令牌');
    const input=add(add(dialog,'label','客户端名称'),'input');input.maxLength=60;input.placeholder='例如：我的桌面助手';
    const mode=accessMode();
    add(dialog,'p','令牌有效期 30 天，可随时撤销。持有人可读取内部评审和未发布草稿，请为每个客户端单独创建。');
    const row=add(dialog,'div','','aiRow');
    button(row,'取消',()=>dialog.close());
    button(row,'创建令牌',async()=>{
      if(!input.value.trim())throw Error('请输入客户端名称');
      const result=await call('create',{label:input.value.trim(),prepare:mode.selectedIndex===1});
      open('令牌仅显示一次');
      add(dialog,'p','环境变量或密码框用「仅复制令牌」。自定义 Authorization 请求头用「复制请求头值」，其中已含 Bearer 前缀。请勿粘贴到聊天、代码或共享文档。');
      const token=add(dialog,'input');token.readOnly=true;token.setAttribute('aria-label','个人令牌');
      token.value=result.token;
      const status=add(dialog,'p');status.setAttribute('role','status');
      const actions=add(dialog,'div','','aiRow');
      for(const [label,prefix] of [['仅复制令牌',''],['复制请求头值','Bearer ']]){
        button(actions,label,async()=>{
          token.value=prefix+result.token;
          try{
            await navigator.clipboard.writeText(token.value);
            status.textContent=prefix?'已复制含 Bearer 前缀的请求头值':'已复制令牌，不含 Bearer 前缀';
          }catch{
            token.focus();token.select();status.textContent='已选中，请按 Ctrl+C 或 ⌘C 复制。';
          }
        });
      }
      button(actions,'完成',()=>dialog.close(),true);await reload();
    },true);
  };
  function votes(parent,title,items){
    if(!items?.length)return;
    add(parent,'h3',title);
    for(const v of items)add(parent,'p',[v.username,v.decision,v.counted_as?'计入'+v.counted_as:'',v.origin_week].filter(Boolean).join(' · ')+'\n'+v.note,'aiText');
  }
  async function show(){
    const pending=await reload();
    open('AI 待确认 · '+owner);
    add(dialog,'p','以下是私人建议。确认后以你的身份正式保存。材料变化或超过一小时需重新准备。');
    if(!pending.length)add(dialog,'p','暂无待确认建议。连接与授权可在「设置」中管理。');
    for(const item of pending){
      const card=add(dialog,'section','','aiCard');
      add(card,'strong','#'+item.topic_id+' · '+item.title);
      add(card,'p',[item.label,item.week||item.reply_week,item.reply_number?'回复 #'+item.reply_number:'',
        '第 '+(item.number||item.round_number)+' 轮','到期 '+until(item.expires)].filter(Boolean).join(' · '));
      if(item.kind==='minutes_note'){
        add(card,'strong','周纪要说明建议 · '+[item.decision||'尚未形成决议',item.budget].filter(Boolean).join(' · '));
        if(item.original_note)add(card,'p','原说明\n'+item.original_note,'aiText');
        add(card,'p','建议说明\n'+item.note,'aiText');
        const actions=add(card,'div','','aiRow');
        button(actions,'丢弃',async()=>{await call('dismiss',{id:item.id});await show()});
        button(actions,'核对并编辑纪要',async()=>{
          await window.SparkMinutes.reviewSuggestion(item,()=>{dialog.close();reload().catch(error)});
        },true);
        continue;
      }
      if(item.kind==='vote'){
        if(item.warning)add(card,'p',item.warning,'aiError');
        if(item.floor)add(card,'p','申请人更新至第 '+item.floor+' 楼');
        votes(card,'本轮已有意见（确认会替换你原有的表态）',item.opinions);
        add(card,'strong','拟表决 · '+item.decision+(item.counted_as?'（计入'+item.counted_as+'）':''));
      }else{
        if(item.progress?.reasons?.length)add(card,'p',item.progress.reasons.join(' · '),'aiError');
        if(item.original_resolution?.decision)add(card,'p','起草时决议 · '+[item.original_resolution.decision,item.original_resolution.note].filter(Boolean).join(' · '));
        if(item.opinions_changed||item.newer_week)add(card,'p','起草依据有变化或已有后续周次，请核对。','aiError');
        votes(card,'起草时意见',item.at_generation?.items);
        votes(card,'对应周意见',item.committee?.opinions);
        if(!item.at_generation?.items?.length)add(card,'p','草稿未记录起草时的委员意见，请核对原始依据。');
        for(const d of item.decisions||[])add(card,'p',[d.decision||d.outcome,d.note||d.summary].filter(Boolean).join(' · '));
        add(card,'p',item.draft_content,'aiText');
        for(const c of item.comments)add(card,'p',c.author+' · '+c.quote+'\n'+c.body);
        if(item.kind==='comment'&&item.my_approval)add(card,'p','确认此批注将同时撤回你对当前草稿的同意。','aiError');
        if(item.kind==='approved'&&item.comments.length)add(card,'p','本轮有批注，请核实后再同意措辞。','aiError');
        if(item.quote)add(card,'p','选中原文 · '+item.quote);
        if(item.target)add(card,'p','附议对象 · '+item.target);
      }
      if(item.note)add(card,'p',item.note,'aiText');
      const actions=add(card,'div','','aiRow');
      button(actions,'丢弃',async()=>{await call('dismiss',{id:item.id});await show()});
      button(actions,'确认'+names[item.kind],async()=>{
        await call('confirm',{id:item.id});
        await show();
        await refreshRecords('meeting-items');await loadReviewBadge();
        if(byId('view-review').classList.contains('active')&&!reviewDirty()){
          await refreshReviewQueues();await selectReviewQueue(reviewQueueMode,Math.max(0,Math.min(reviewIndex,reviewList.length-1)));
        }
      },true);
    }
    button(dialog,'关闭',()=>dialog.close());
  }
  inbox.onclick=()=>show().catch(error);
  byId('aiReload').onclick=()=>reload().catch(error);
  window.addEventListener('focus',()=>{if(owner&&!dialog.open)reload().catch(()=>{})});
  window.committeeAI=(state,id)=>{
    owner=state.mcp_enabled?state.session.forum_username:'';
    inbox.hidden=panel.hidden=!owner;
    if(!owner){if(id)toast('请使用绑定的委员会钱包登录后再发起连接',true);return}
    endpoint=state.mcp_endpoint || location.origin+'/mcp';
    byId('aiEndpoint').textContent=endpoint;
    setup();
    reload().catch(error);
    if(id)consent(id).catch(error);
  };
})();
