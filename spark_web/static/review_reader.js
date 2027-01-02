/* Read-only thread navigation. The meeting editor owns every write and draft. */
window.SparkReader=(()=>{
  'use strict';
  const roles=new Map([['applicant','申请人'],['committee','委员'],['community','社区']]);
  const kinds=new Map([['prior_requirement','上次要求'],['effective_change','有效变更'],
    ['original_grant','立项约定'],['current_submission','本次提交'],['lead','待核线索']]);
  const prompts={
    milestone:'对照上次要求，哪些交付能复现？还缺什么证据？',
    final:'立项时承诺的内容交齐了吗？哪些部分可以验收？',
    payment:'这次请款对应哪次交付？对照已付和未付款项，建议支付多少？',
    scope:'对比原约定，哪些交付要增加、调整或取消？',
    extension:'原定何时交付？这次申请延到哪天，会影响哪些里程碑？',
    question:'申请人具体在问什么？已有回复能否解决？',
    progress:'上次约定的进展有了吗？需要跟进哪一件事？',
    pending:'要做什么，怎么验证？预算和交付计划是否合理？',
    pre_review:'材料是否齐全？有哪些问题要先请申请人说明？',
    submitted:'对照上次要求，本次补充了什么？还有哪些疑问？'
  };
  const valid=n=>/^[1-9]\d{0,14}$/.test(String(n));
  const stamp=s=>s?fmtDate(s):'时间未知';
  function add(parent,tag,style='',text=''){
    const el=document.createElement(tag);
    if(style)el.className=style;
    if(text)el.textContent=text;
    parent.append(el);
    return el;
  }
  function button(parent,text,click,style){
    const b=add(parent,'button',style,text);
    b.type='button';b.onclick=click;
    return b;
  }
  function talk(parent,topic,floor,label){
    if(valid(topic)&&valid(floor))parent.append(miFloorLink(topic,floor,label||'#'+floor+' ↗'));
  }
  function role(post){
    if(post.restricted)return '不可见';
    if(!post.username&&post.role==='community')return '身份未知';
    return roles.get(post.role)||'身份未知';
  }
  function byline(post){
    const own=post.username&&post.username.toLowerCase()===forumMember(state.session)?'（我）':'';
    return [role(post),!post.restricted&&post.username?'@'+post.username+own:''].filter(Boolean).join(' ');
  }
  // Runs of blank lines are an artefact of the plain-text archive.
  function postText(post){
    if(post.restricted)return '此楼当前不可见，无法核对正文。';
    return post.text?.replace(/\n(?:[^\S\n]*\n){2,}/g,'\n\n')||'未收录正文，请回原帖核对。';
  }
  // Bare web addresses become links. Everything else stays literal text.
  function literal(parent,text,index=-1,length=0){
    // Highlight within spans, never turn half a URL into a link.
    function span(node,start,end){
      const a=Math.max(index,start),b=Math.min(index+length,end);
      if(a>=b)return node.append(text.slice(start,end));
      node.append(text.slice(start,a));
      add(node,'mark','',text.slice(a,b));
      node.append(text.slice(b,end));
    }
    let at=0;
    for(const m of text.matchAll(/https?:\/\/[^\s<>"'，。；、（）「」]+/g)){
      const url=m[0].replace(/[.,;:!?)\]]+$/,'');
      span(parent,at,m.index);
      const a=add(parent,'a');
      span(a,m.index,m.index+url.length);
      a.href=url;a.target='_blank';a.rel='noopener noreferrer';
      at=m.index+url.length;
    }
    span(parent,at,text.length);
  }
  function matches(ref,post){
    return ref&&post&&!post.restricted&&!post.partial&&post.post_id&&ref.post_id===post.post_id&&
      ref.revision&&ref.revision===post.revision;
  }
  // Only index literal text. In particular, a currency match is not an award.
  function landmarks(text){
    const sections=[],heads=[];
    if(text.length<520)return sections;
    let at=0;
    for(const line of text.split('\n')){
      const title=line.trim();
      if(title.length<=90&&!/[。；;，,：:.]$/.test(title)&&
         /^(#{1,4}\s+\S|\d{1,2}[.、)]\s*[^\d\s]|\d{1,2}(\.\d{1,2})+[.、)]?\s+\S|[一二三四五六七八九十]{1,3}、\S|第[一二三四五六七八九十\d]+[章节部分阶段期])/.test(title))
        heads.push({label:title.replace(/^#+\s*/,''),index:at});
      at+=line.length+1;
    }
    const top=heads.filter(h=>!/^\d+\.\d/.test(h.label));
    if(heads.length>2)return heads.length>12&&top.length>2?top:heads;
    for(const [label,pattern] of [
      ['目标',/目标|要解决|objectives?|goals?|summary/i],
      ['交付',/交付|里程碑|deliverables?|milestones?/i],
      ['验证',/验收|试用|测试|验证|test results?|verification|acceptance/i],
      ['时间',/周期|时间[表线]|进度安排|计划完成|timeline|schedule|deadline/i],
      ['预算',/预算|申请金额|资助金额|费用|budget|funding request|cost breakdown/i],
      ['代码',/github\.com|代码仓库|source code/i]
    ]){
      const index=text.search(pattern);
      if(index>=0)sections.push({label,index});
    }
    return sections.sort((a,b)=>a.index-b.index);
  }
  // A newer reply can be a courtesy message. Only the reviewed item can set the target.
  function targetFor(value,subject){
    const primary=subject==='primary';
    const item=value.matters?.items?.find(i=>primary?i.primary:!i.primary&&i.id===subject);
    if(!primary&&!item)return null;
    const progress=value.bucket==='in_progress';
    const kind=item?.kind||(progress?value.execution?.scene||'progress':value.bucket);
    const floor=Number(item?.floor||(progress&&value.execution?.request_floor)||value.floor);
    const resolved=primary?(progress?(floor||0)+'/'+kind:value.bucket):subject;
    const label=item?.label||({pending:'立项评审',pre_review:'预审',submitted:'补件评审',progress:'日常跟进',
      milestone:'阶段交付评审',final:'最终交付评审'})[kind]||'主事项';
    return {primary,item,kind,floor,resolved,label:label+(valid(floor)?' · #'+floor:'')};
  }
  function checkPage(data,query,target,value,snapshot){
    const {evidence:e,personal,adopted}=data;
    if(data.schema!=='spark.review.thread.v1'||!Array.isArray(data.posts)||!data.snapshot||
       data.topic_id!==query.topic_id||data.week!==query.week||snapshot&&data.snapshot!==snapshot||
       e?.schema!=='spark.review.evidence.v1'||e.topic_id!==data.topic_id||e.week!==data.week||
       e.subject!==query.subject||e.round_number!==value.number||e.resolved_subject!==target.resolved||
       personal?.primary!==target.primary||personal.subject!==target.resolved||
       (target.floor&&Number(e.target_floor)!==target.floor)||
       (value.materials?.version&&adopted?.version!==value.materials.version))
      throw Object.assign(Error('材料与当前事项不一致'),{status:409});
  }
  function readThread(root,query,target,value,kept,again,refreshEditor){
    const find=s=>root.querySelector(s);
    const basis=find('.mi-reader-basis'), material=find('.mi-reader-material');
    const currentSession=captureReadSession(), signal=new AbortController();
    let meta,execution,after,browse=0,showing=target.floor,blocked=true,selected=target.floor,home=0,pinned=null,paging=false;
    const posts=new Map();
    let compare,references,previous=true;
    const active=()=>!signal.signal.aborted&&root.isConnected&&miDetailBody.dataset.topic===query.topic_id;
    function fail(error){
      if(!root.isConnected)return;
      signal.abort();blocked=true;pinned=null;
      posts.clear();
      find('.mi-read-tabs [data-tab="basis"]').textContent='依据';
      basis.replaceChildren();material.replaceChildren();
      const denied=error.sessionChanged||[401,403].includes(error.status);
      const warning=denied?'无法核对登录身份。请先复制未提交的文字，再刷新工作台。':
        [400,409].includes(error.status)?'材料、轮次或事项已变化。请刷新意见，重新核对本次材料。':
        '暂时无法载入本事项的原文。可重试或收起评审，回到详情查看原帖。';
      add(material,'p','mi-read-warning',warning).setAttribute('role','alert');
      if(!denied)button(material,'重新核对',()=>find('.mi-reader-reload').click());
      add(basis,'p','muted','未能核对本事项的依据。');
    }
    const identity=p=>p&&{floor:p.floor,post_id:p.post_id,revision:p.revision};
    // A scroll position only means something while the same rows are open.
    // Identify a section by its offset and archived revision, not its (possibly repeated) heading.
    const opened=new Map(kept?.opened),folds=new Map();
    function fold(parent,key,style='',initial=false){
      const row=add(parent,'details',style);
      row.open=opened.get(key)??initial;
      folds.set(key,row);
      return row;
    }
    function remember(){
      for(const [key,row] of folds)opened.set(key,row.open);
      return opened;
    }
    const place=()=>blocked?null:{pinned:identity(pinned),target:identity(posts.get(selected)),showing,home,
      opened:remember(),basis:basis.scrollTop,material:material.scrollTop};
    // A follow-up read failed. True means the text on screen is still good.
    function survives(error,restoring,then){
      if(!currentSession())error={sessionChanged:true};
      if(error.offline||[408,429,500,502,503,504].includes(error.status))return true;
      // A scan can expire an unchanged snapshot. Retry the whole read once per
      // action, even if intermediate pages succeed before a later page fails.
      if(error.expired&&!(restoring&&kept?.again)&&!blocked){
        const at={...place(),again:true,then};
        signal.abort();again(at);
      }else fail(error);
      return false;
    }
    async function get(params){
      // A historical reference record has its own snapshot. Verify it against
      // this reader's member-bound snapshot before exposing any of the text.
      const historical=Boolean(params.reference_revision);
      const snapshot=historical?null:meta?.snapshot;
      const args=new URLSearchParams({...query,...params});
      if(previous)args.set('compare','previous');
      if(snapshot)args.set('snapshot',snapshot);
      let response;
      try{
        response=await api('/api/meeting-items/thread?'+args,{signal:signal.signal});
      }catch(error){
        if(!meta&&previous&&error.status===400&&active()&&currentSession()){
          previous=false;
          return get(params);
        }
        if(snapshot&&error.status===409)error.expired=true;
        if(error instanceof TypeError)error.offline=true;
        throw error;
      }
      if(!active()||!currentSession())throw Object.assign(Error(),{sessionChanged:true});
      checkPage(response,query,target,value,snapshot);
      if(historical){
        await get({limit:1});
        if(response.reference_context!==meta.reference_context||response.reference_record?.id!==params.reference_revision)
          throw Object.assign(Error(),{status:409});
      }
      return response;
    }
    function collect(rows){
      for(const post of rows){
        if(!valid(post.floor)||!Number.isInteger(post.floor))throw Error('楼层编号无效');
        posts.set(post.floor,post);
      }
    }
    async function floorData(floor,revision){
      const params={floor};
      if(revision)params.revision=revision;
      const page=await get(params);
      const post=page.posts[0];
      if(page.posts.length!==1||post.floor!==floor||revision&&post.revision!==revision)
        throw Object.assign(Error(),{status:409});
      return post;
    }
    function jump(parent,n,caption){
      const b=button(parent,caption||'#'+n,()=>visit(n),'mi-read-link');
      b.title='查看第 '+n+' 楼，评审事项不变';
      return b;
    }
    function links(parent,numbers){
      for(const n of numbers||[])if(valid(n))jump(parent,Number(n));
    }
    function edits(parent,numbers){
      for(const n of numbers)if(valid(n)){
        const b=button(parent,'#'+n,()=>{
          find('.mi-read-changes').open=false;
          visit(Number(n),null,{compare:'week'});
        },'mi-read-link');
        b.title='对照第 '+n+' 楼与我本周上次表态时的原文';
      }
    }
    function excerpt(parent,post,length){
      const text=postText(post),body=add(parent,'div','mi-reader-text');
      references?.source(body,post);
      const chars=text.length>length?Array.from(text):null;
      if(!chars||chars.length<=length)literal(body,text);
      else{
        const closed='展开全文，余下 '+(chars.length-length)+' 字';
        const start=chars.slice(0,length).join('')+'…';
        const key=basis.contains(parent)&&JSON.stringify(['text',length,identity(post)]);
        const toggle=button(parent,closed,()=>{
          const expand=toggle.getAttribute('aria-expanded')!=='true';
          if(key)opened.set(key,expand);
          show(expand);
        },'mi-read-link');
        function show(expand){
          body.toggleAttribute('data-shortened',!expand);
          body.replaceChildren(expand?'':start);
          if(expand)literal(body,text);
          toggle.setAttribute('aria-expanded',String(expand));
          toggle.textContent=expand?'收起全文':closed;
        }
        show(Boolean(key&&opened.get(key)));
      }
    }
    // A condition can stand anywhere in a post. Cut only a very long one.
    const chinese=text=>/[\u4e00-\u9fff]/.test(text.slice(0,200));
    const whole=(parent,post)=>excerpt(parent,post,chinese(postText(post))?1200:2400);
    function source(parent,ref){
      const block=add(parent,'section','mi-reader-source');
      const post=ref.topic_id===query.topic_id&&posts.get(ref.floor);
      const verified=matches(ref,post);
      const line=add(block,'div','mi-read-byline');
      if(verified)jump(line,ref.floor);
      add(line,'strong','',ref.relation);
      talk(line,ref.topic_id,ref.floor,(ref.topic_id===query.topic_id?'':'主题 '+ref.topic_id+' · ')+'原楼 #'+ref.floor+' ↗');
      if(verified)add(block,'p','muted',[ref.status,ref.reason].filter(Boolean).join(' · '));
      if(verified){
        add(block,'p','mi-read-byline',byline(post)+' · '+stamp(post.created_at));
        whole(block,post);
      }else add(block,'p','mi-read-warning',ref.topic_id!==query.topic_id?
        '关联主题，请回原楼核对。':'无法匹配完整原文和版本，请回原楼核对。');
    }
    // A candidate is a forum statement, never a formal requirement by inference.
    function said(cited=citedFloors()){
      return [...posts.values()].filter(p=>role(p)==='委员'&&p.floor<selected&&!cited.has(p.floor))
        .sort((a,b)=>b.floor-a.floor);
    }
    function citedFloors(){
      return new Set(meta.evidence.items.filter(r=>r.subject===query.subject&&r.topic_id===query.topic_id&&
        r.kind!=='lead'&&matches(r,posts.get(r.floor))).map(r=>r.floor));
    }
    // A collapsed preview always starts at the beginning. Even a greeting
    // can contain an exception, deadline or change to a previous decision.
    const ROW=window.SparkReviewCues?.ROW||180;
    function brief(text){
      const line=text.replace(/\s+/g,' ');
      const prefix=Array.from(line.slice(0,ROW*2)).slice(0,ROW).join('');
      return prefix.length<line.length?prefix+'…':line;
    }
    function statement(parent,post,open){
      const row=open?add(parent,'section','mi-reader-source'):fold(parent,JSON.stringify(identity(post)),'mi-reader-source');
      const line=add(row,open?'div':'summary',open?'mi-read-byline':'');
      if(open){jump(line,post.floor);add(line,'span','',byline(post)+' · '+stamp(post.created_at))}
      else{
        line.textContent='#'+post.floor+' '+byline(post)+' · '+stamp(post.created_at).split(' ')[0]+' · '+brief(postText(post));
        jump(row,post.floor);
      }
      whole(row,post);
    }
    function none(){
      if(after!=null||!meta.complete||meta.restricted)return '尚未核实本项上次的正式要求。';
      return [...posts.values()].some(p=>role(p)==='委员'&&p.floor<selected)?
        '没有核实到本项上次的正式要求。':'已收录的提交前发言中没有委员发言。';
    }
    // An applicant usually answers a request by editing the first post, so it is then part of the submission.
    const proposal=['pending','pre_review','submitted'].includes(target.kind),answered=proposal&&target.floor>1;
    // One part of the first post, complete and with its place in the original.
    function part(parent,{label,index,text},open){
      const cue=open!==undefined;
      const row=fold(parent,JSON.stringify(['part',cue,index,identity(posts.get(1))]),'mi-reader-source',open);
      if(cue)row.classList.add('mi-cue-section');
      add(row,'summary','',label);
      button(row,'在原文中定位',()=>visit(1,null,index),'mi-read-link');
      const body=add(row,'div','mi-reader-text');
      references?.source(body,posts.get(1),null,index);
      literal(body,text);
    }
    const edited=grant=>grant&&Date.parse(posts.get(1)?.updated_at)>Date.parse(grant.created_at)?
      '首帖在立项后编辑过，'+stamp(posts.get(1).updated_at)+'。':'';
    const terms='金额和范围请核对立项公告及已确认的变更。';
    // The first post can still ask for another sum than the one that was approved.
    function approved(grants){
      if(!execution||meta.stale||!globalThis.PartialSettlement)return;
      // Only show registered amounts beside their own verified announcement. Never use a proposal budget.
      const {grant_usd,grant_ckb,grant_source,paid_ckb,warning}=execution;
      const ref=grants.find(r=>r.topic_id===query.topic_id&&valid(r.floor)&&
        grant_source==='https://talk.nervos.org/t/'+query.topic_id+'/'+r.floor&&
        matches(r,posts.get(r.floor))&&role(posts.get(r.floor))==='委员');
      if(!ref)return;
      if(ref.status!=='已核实'){
        const line=add(basis,'p','mi-read-warning',(ref.reason||'立项金额待核对')+'。见');
        jump(line,ref.floor);
        return;
      }
      const {normalizeAmount,formatAmount}=globalThis.PartialSettlement;
      const sum=[[grant_usd,'USD'],[grant_ckb,'CKB']].filter(a=>normalizeAmount(...a))
        .map(a=>formatAmount(...a)).join(' / ');
      if(!sum)return;
      // This is the review snapshot, not a live balance. Historical payments can be a lower bound.
      const paid=!warning&&normalizeAmount(paid_ckb,'CKB')?'已付 '+formatAmount(paid_ckb,'CKB'):'已付金额待核对';
      const line=add(basis,'div','muted','登记的立项总额 '+sum+'，'+paid+'。见');
      jump(line,ref.floor);
      if(warning){
        const info=fold(line,'funds');
        add(info,'summary','mi-read-warning','查看资金登记提醒');
        add(info,'p','',warning);
      }
    }
    function promised(recent,grant){
      const first=posts.get(1),report=posts.get(selected);
      if(proposal||target.kind==='question'||selected===1||meta.stale||
         ![first,report].every(p=>p?.text&&!p.partial&&role(p)==='申请人'))return;
      const adopted=meta.evidence.items.some(r=>r.subject===query.subject&&r.topic_id===query.topic_id&&
        r.source_type==='talk'&&r.kind==='current_submission'&&r.floor===selected&&r.status==='已核实'&&matches(r,report));
      if(!adopted)return;
      const found=window.SparkReviewCues?.stage(postText(first),postText(report));
      if(!found)return;
      add(basis,'h3','','首帖中的 '+found.name);
      const line=add(basis,'p','muted','申请人原文。'+terms);
      // A later statement may have changed this part. Name it, because it can stand below the fold.
      if(recent.length){line.append(' 另见委员发言');links(line,recent)}
      if(edited(grant))add(line,'span','mi-read-warning',' '+edited(grant));
      if(found.parts.length>1)line.append(' 同一阶段有多处原文。');
      for(const [i,p] of found.parts.entries()){
        const label=found.parts.length>1?p.label+'（第 '+(i+1)+' 处）':p.label;
        part(basis,{...p,label},i===0&&p.text.length<=1200);
      }
    }
    function original(parent,length,grant){
      const first=posts.get(1);
      if(!first)return;
      add(parent,'h3','','原申请');
      const line=add(parent,'div','mi-read-byline');
      jump(line,1);line.append(byline(first));
      talk(line,query.topic_id,1,'原帖 ↗');
      add(parent,'p','muted',first.restricted?'首帖不可见。':(edited(grant)||'当前收录的首帖，可能经过编辑。')+
        (proposal?'':terms));
      if(showing!==1)excerpt(parent,first,length);
      if(!first.restricted){
        const text=postText(first),marks=landmarks(text);
        // Once a project runs, the applicant's own headings open next to the submission, each part complete.
        const parts=!proposal&&!first.partial&&marks.length>2&&
          marks.every(m=>text.slice(m.index).replace(/^#+\s*/,'').startsWith(m.label));
        if(marks.length)add(parent,'h3','',parts?'首帖各节':'在首帖中定位');
        for(const [i,{label,index}] of marks.entries()){
          if(parts){
            part(parent,{label,index,text:text.slice(index,marks[i+1]?.index).trimEnd()});
            continue;
          }
          const b=button(parent,'',()=>visit(1,null,index),'mi-read-row');
          add(b,'strong','',label);
          if(text.startsWith(label,index))continue;
          add(b,'span','',text.slice(index,index+64));
        }
      }
    }
    // Both layouts use the same destinations. A local scroll leaves the
    // open article, selected matter and unsent opinion untouched.
    const menus=[basis.parentElement,find('.mi-read-tabs')].map(parent=>{
      const menu=add(parent,'select','mi-basis-jump');
      menu.setAttribute('aria-label','定位评审依据');
      menu.hidden=true;
      if(parent===basis.parentElement)parent.insertBefore(menu,basis);
      signal.signal.addEventListener('abort',()=>menu.remove(),{once:true});
      return menu;
    });
    function indexBasis(){
      const heads=[...basis.querySelectorAll(':scope > h3')];
      for(const menu of menus){
        menu.hidden=heads.length<2;
        menu.replaceChildren(new Option('跳到…',''),new Option('回到开头','top'));
        heads.forEach((h,i)=>menu.add(new Option(h.firstChild.textContent,String(i))));
        menu.onchange=()=>{
          const key=menu.value;
          menu.value='';
          if(key==='top'){basis.scrollTop=0;return}
          const h=heads[key];
          if(!h)return;
          h.tabIndex=-1;
          h.focus({preventScroll:true});
          basis.scrollTop+=h.getBoundingClientRect().top-basis.getBoundingClientRect().top-6;
        };
      }
    }
    function renderBasis(){
      remember();folds.clear();basis.replaceChildren();
      const refs=meta.evidence.items.filter(ref=>ref.subject===query.subject&&ref.source_type==='talk');
      const group=k=>refs.filter(r=>r.kind===k);
      const cited=citedFloors(),asked=said(cited);
      const detail=target.primary||['final','milestone'].includes(target.kind);
      const grant=group('original_grant').find(r=>r.topic_id===query.topic_id&&matches(r,posts.get(r.floor)));
      const tab=find('.mi-read-tabs [data-tab="basis"]');
      tab.textContent=pinned?'依据 · #'+pinned.floor:'依据';
      if(pinned){
        const line=add(basis,'h3','mi-read-pinned','对照中 · #'+pinned.floor+' '+byline(pinned));
        if(pinned.current_revision&&pinned.current_revision!==pinned.revision)line.append(' · 历史版本');
        talk(line,query.topic_id,pinned.floor,'原楼 ↗');
        button(line,'取消',()=>{pinned=null;renderBasis()},'mi-read-link');
        excerpt(basis,pinned,900);
      }
      if(!proposal)approved(group('original_grant'));
      const hasBasis=group('prior_requirement').length||group('effective_change').length;
      // A later request on this thread may be about a different matter.
      const superseded=(value.matters?.items||[]).some(i=>i.kind!=='question'&&Number(i.floor)>selected);
      const newer=!valid(selected)?[]:[...posts.values()].filter(p=>role(p)==='委员'&&p.floor>selected&&!cited.has(p.floor))
        .sort((a,b)=>b.floor-a.floor);
      // What members said before the approval is settled by it.
      const since=asked.filter(p=>p.floor>(grant?.floor||0)),before=asked.slice(since.length);
      // Open the newest statements until there is enough to read. A payment notice and a short post fit one line.
      const spoken=[...(superseded?[]:newer),...since].filter(p=>p.partial||!window.SparkReviewCues?.notice(postText(p))),open=new Set();
      let room=hasBasis?1:1200;
      for(const p of spoken){
        const text=postText(p);
        if(room<=0)break;
        if(text.length<=ROW)continue;
        open.add(p);room-=text.length*(chinese(text)?2:1);
      }
      if(!open.size&&spoken.length)open.add(spoken[0]);
      function statements(list,title,hint){
        if(!list.length)return;
        add(basis,'h3','',title);
        const line=hint&&add(basis,'p','muted',hint);
        if(line&&list.length>1){line.append(' 最近两楼');links(line,list.slice(0,2).map(p=>p.floor))}
        for(const p of list)statement(basis,p,open.has(p));
      }
      if(proposal&&!(answered&&asked.length))original(basis,280);
      for(const kind of ['prior_requirement','effective_change','original_grant']){
        // Verified requirements and amendments come before what members said.
        if(kind==='original_grant'){
          const title=target.kind==='question'?'提问之后的委员发言':'本次提交后的委员发言';
          if(superseded&&newer.length){
            const box=fold(basis,'later');
            add(box,'summary','',title+' · '+newer.length+' 楼，其后另有事项，请核对针对哪一项');
            for(const p of newer)statement(box,p);
          }else statements(newer,title,'请核对发言是否针对本项。');
          promised(spoken.slice(0,3).map(p=>p.floor),posts.get(grant?.floor));
          statements(since,'委员在本次提交前的发言','仅作线索，尚未核实哪条是正式要求。'+(detail?'':'其他事项的要求不自动适用于本项。'));
        }
        const records=group(kind);
        if(!records.length){
          if(!proposal&&kind!=='effective_change'&&!(kind==='prior_requirement'&&(asked.length||newer.length)))add(basis,'p','muted',
            kind==='prior_requirement'?none():'尚未核实本项的立项约定。');
          continue;
        }
        add(basis,'h3','',kinds.get(kind));
        for(const ref of records)source(basis,ref);
        if(kind==='original_grant'){
          const line=add(basis,'p','mi-read-warning','立项公告只说明当时的约定，请核对后续变更。');
          const later=grant?[...newer,...asked].filter(p=>p.floor>grant.floor):[];
          if(later.length){line.append(' 此后委员发言');links(line,later.map(p=>p.floor))}
        }
      }
      if(!proposal)original(basis,280,posts.get(grant?.floor));
      statements(before,'立项前的委员发言');
      const leads=group('lead').filter(r=>r.topic_id!==query.topic_id||r.floor!==1);
      if(leads.length){
        const details=fold(basis,'leads');
        add(details,'summary','','待核线索 · '+leads.length+' 条');
        for(const ref of leads)source(details,ref);
      }
      const missing=(meta.evidence.missing||[]).map(k=>kinds.get(k)).filter(Boolean);
      if(missing.length)add(basis,'p','muted','尚未核实的关联包括'+missing.join('、')+'。可查阅楼层目录，不能据此判断没有相关记录。');
      indexBasis();
    }
    function changes(parent){
      const {adopted:a,personal:p}=meta;
      const box=add(parent,'details','mi-read-changes');
      const changed=p.available&&(p.added.length||p.edited.length||p.unavailable.length);
      const awaiting=value.materials?.awaiting_sync;
      box.open=Boolean(awaiting||a.pending);
      const counts=changed?[p.added.length?'新增 '+p.added.length+' 楼':'',
        p.edited.length?'编辑 '+p.edited.length+' 楼':'',p.unavailable.length?'无法核对 '+p.unavailable.length+' 楼':''].filter(Boolean):[];
      add(box,'summary','',awaiting?'本期材料待同步':a.pending?'本轮材料待核对':
        changed?'我上次表态后 · '+counts.join('，'):'材料版本和采集记录');
      const adopted=add(box,'p','','本轮采用的材料');
      if(a.available&&a.basis_floor){
        jump(adopted,a.basis_floor);
        if(a.changed_floors?.length){adopted.append('有变化的楼层');links(adopted,a.changed_floors)}
      }else adopted.append('暂不可核实。');
      if(!p.available)add(box,'p','',p.reason||'没有可核实的本人表态依据。');
      else{
        add(box,'p','','我上次表态后（本周 · '+stamp(p.at)+'）'+(changed?'':'未发现楼层变化。'));
        for(const [key,label] of [['added','新增'],['edited','编辑'],['unavailable','无法核对']]){
          if(!p[key].length)continue;
          const line=add(box,'p','',label);
          if(key==='edited')edits(line,p[key]);
          else links(line,p[key]);
        }
      }
      add(box,'p','muted','采集于 '+stamp(meta.observed_at)+'。');
      compare=window.SparkCompare?.mount({box,meta,query,selected,posts,get,visit,active,survives});
    }
    function article(post,position){
      showing=post.floor;
      const box=find('.mi-reader-article');
      box.replaceChildren();
      const line=add(box,'div','mi-read-byline');
      add(line,'strong','','#'+post.floor+' '+byline(post));
      talk(line,query.topic_id,post.floor,'打开原楼 ↗');
      if(!post.restricted){
        const time=add(box,'p','muted',stamp(post.created_at)+
          (post.updated_at&&post.updated_at!==post.created_at?' · 编辑于 '+stamp(post.updated_at):''));
        if(post.revision)time.title='版本 '+post.revision;
        if(post.text)add(box,'p','muted','归档只有文字。图片、链接地址、表格、引用和删除线请看原楼。');
        if(post.partial)add(box,'p','mi-read-warning','部分正文，请回原帖核对。');
        if(post.post_id&&!post.revisions){
          button(line,'核对版本',()=>visit(post.floor),'mi-read-link');
        }else if(post.revisions?.length===1)add(line,'span','muted','仅收录一个版本');
        if(post.floor!==selected)button(line,'放到左栏对照',()=>{
          pinned=post;renderBasis();basis.scrollTop=0;visit(selected);
        },'mi-read-link');
        if(post.current_revision&&post.revision!==post.current_revision)
          add(box,'p','mi-read-warning','正在查看历史版本，不改变评审依据。');
        if(post.revisions?.length>1){
          const versions=add(box,'select');versions.setAttribute('aria-label','原楼版本');
          for(const v of post.revisions){
            versions.add(new Option((v.revision===post.current_revision?'当前':'历史')+' · '+stamp(v.updated_at),v.revision));
          }
          versions.value=post.revision;
          versions.onchange=()=>visit(post.floor,versions.value);
        }
      }
      // The return button can wrap the sticky bar. Measure it before scrolling.
      find('.mi-reader-home').disabled=showing===target.floor&&(!post.current_revision||post.current_revision===post.revision);
      if(!find('.mi-reader-home').disabled)
        add(line,'span','mi-read-warning','正在查阅，仍评 '+target.label);
      const comparison=add(box,'div','mi-reader-compare');
      compare?.article?.(post,comparison,position?.compare);
      const body=add(box,'div','mi-reader-text');
      references?.source(body,post,line);
      const text=postText(post),needle=find('.mi-reader-search').value.trim();
      function go(index,length){
        body.replaceChildren();literal(body,text,index,length);
        const mark=body.querySelector('mark');
        if(!mark)return;
        material.scrollTop+=mark.getBoundingClientRect().top-material.getBoundingClientRect().top-
          find('.mi-read-bar').offsetHeight-38;
      }
      literal(body,text);
      const menu=find('.mi-read-sections');
      menu.replaceChildren(new Option('段落定位',''),new Option('回到开头','start'));
      for(const {label,index} of landmarks(text))menu.add(new Option(label,String(index)));
      if(text.length>1800){
        for(const percent of [25,50,75]){
          const i=Math.floor(text.length*percent/100);
          menu.add(new Option(percent+'% · '+text.slice(i,i+18),String(i)));
        }
      }
      menu.add(new Option('查看其他发言','context'));
      menu.onchange=()=>{
        const key=menu.value;
        menu.value='';
        if(key==='context')material.scrollTop+=find('.mi-reader-context').getBoundingClientRect().top-
          material.getBoundingClientRect().top-find('.mi-read-bar').offsetHeight-15;
        else if(key==='start')material.scrollTop=0;
        else if(key)go(Number(key),16);
      };
      const index=needle?text.toLowerCase().indexOf(needle.toLowerCase()):-1;
      if(position?.compare){
        if(position.compare==='week'&&comparison.childElementCount)
          material.scrollTop+=comparison.getBoundingClientRect().top-material.getBoundingClientRect().top-find('.mi-read-bar').offsetHeight-12;
      }else if(position&&typeof position==='object'&&!post.restricted&&post.text){
        const raw=Array.from(post.text);
        const offset=n=>n?postText({text:raw.slice(0,n).join('')}).length:0;
        const start=offset(position.start);
        go(start,offset(position.end)-start);
      }else if(position!=null)go(position,16);
      else if(index>=0)go(index,needle.length);
    }
    function renderContext(){
      const context=find('.mi-reader-context');
      context.replaceChildren();
      const records=meta.evidence.items.filter(r=>r.subject===query.subject&&r.topic_id===query.topic_id);
      const related=records.filter(r=>r.kind==='current_submission'&&r.floor!==target.floor);
      if(related.length){
        add(context,'h3','','同一事项的其他材料');
        for(const r of related)source(context,r);
      }
      // Keep corrections, questions and community posts in order. A reply is
      // neither a new voting target nor proof of a committee requirement.
      const rows=[...posts.values()].sort((a,b)=>a.floor-b.floor);
      const last=Math.max(0,...records.filter(r=>r.kind==='prior_requirement'&&r.floor<target.floor).map(r=>r.floor));
      const asked=said()[0]?.floor;
      const grant=records.find(r=>r.kind==='original_grant');
      const start=Math.min(selected,last||asked||grant?.floor||1);
      const browseAll=()=>{directory.open=true;search.focus();material.scrollTop=0};
      function surroundings(title,group,limit=20){
        if(!group.length)return;
        add(context,'h3','',title);
        // The newest floors can hold a correction. Say what is left out.
        if(group.length>limit)button(context,'另有较早的 '+(group.length-limit)+' 楼未列出，请在楼层目录查看',browseAll,'mi-read-link');
        for(const p of group.slice(-limit)){
          const row=add(context,'div','mi-read-related');row.dataset.context=p.floor;
          jump(row,p.floor,'#'+p.floor+' '+byline(p));
          if(p.partial)row.append(' · 部分正文');
          // The newest floor is often a reminder. The answer itself stands in the posts around it.
          if(role(p)==='申请人')whole(row,p);
          else excerpt(row,p,168);
        }
      }
      const near=rows.filter(p=>p.floor>start&&p.floor!==target.floor&&!related.some(r=>r.floor===p.floor));
      const later=near.filter(p=>p.floor>target.floor),notice=find('.mi-reader-later');
      surroundings('本次提交后的发言',later);
      surroundings(last?'上次要求与本次提交之间':asked?'委员 #'+asked+' 发言与本次提交之间':
        grant?'立项公告 #'+grant.floor+' 与本次提交之间':'提交前的发言',near.filter(p=>p.floor<target.floor));
      notice.replaceChildren();notice.hidden=!later.length&&after==null;
      if(after!=null)button(notice,paging?'正在核对后续楼层…':'还有楼层未载入，打开目录继续',browseAll,'mi-read-link');
      if(later.length)add(notice,'strong','','本次提交之后又有 '+later.length+' 楼');
      // A literal mention of this floor is the best hint at a correction or an objection.
      const cites=p=>!p.restricted&&RegExp('(?:#|第\\s*)'+target.floor+'(?!\\d)').test(p.text||'');
      for(const name of ['','申请人','委员','社区','身份未知']){
        const group=later.filter(p=>name?role(p)===name&&!cites(p):cites(p));
        if(!group.length)continue;
        const part=add(notice,'span',name?'':'mi-reader-cites',(name||'提到 #'+target.floor+' 的有')+
          (group.length>6?' '+group.length+' 楼，最近的是':''));
        for(const p of group.slice(-6))button(part,'#'+p.floor,()=>{
          const row=context.querySelector('[data-context="'+p.floor+'"]');
          if(!row)return visit(p.floor);
          material.scrollTop+=row.getBoundingClientRect().top-material.getBoundingClientRect().top-find('.mi-read-bar').offsetHeight-8;
        },'mi-read-link');
      }
      const mine=meta.personal.available&&!meta.stale?meta.personal.edited:[];
      if(mine.length){
        notice.hidden=false;
        const part=add(notice,'span','','对照我本周表态后改过的楼层');
        edits(part,mine.slice(-6));
        if(mine.length>6)part.append('（共 '+mine.length+' 楼，展开上方记录看全部）');
      }
      // An applicant may answer by editing an older post, usually the first one.
      const voice=posts.get(last)||said()[0]||rows.filter(p=>role(p)==='委员').pop();
      const edited=voice?rows.filter(p=>!p.restricted&&!mine.includes(p.floor)&&p.floor<voice.floor&&
        Date.parse(p.updated_at)>Date.parse(voice.created_at)):[];
      if(edited.length){
        notice.hidden=false;
        const part=add(notice,'span','','委员 #'+voice.floor+' 发言以后编辑过');
        for(const p of edited.slice(-6))button(part,'#'+p.floor,()=>visit(p.floor),'mi-read-link');
      }
      if(answered&&asked&&showing!==1)original(context,600);
      if(grant)surroundings('立项前的讨论',rows.filter(p=>p.floor>1&&p.floor<grant.floor).slice(-4));
      const listed=new Set([1,target.floor,...related.map(r=>r.floor),...records.map(r=>r.floor),...said().map(p=>p.floor),
        ...[...context.querySelectorAll('[data-context]')].map(e=>Number(e.dataset.context))]);
      const hidden=rows.filter(p=>!listed.has(p.floor)).length;
      if(rows.length)button(context,'查阅所有楼层'+(hidden?'，这一页没有列出 '+hidden+' 楼':''),browseAll);
    }
    const directory=document.createElement('details'),search=document.createElement('input');
    const filter=document.createElement('select');
    const results=document.createElement('div');
    function list(){
      const needle=search.value.toLowerCase().trim(),rows=[...posts.values()].sort((a,b)=>a.floor-b.floor);
      results.replaceChildren();
      const found=rows.filter(p=>(!filter.value||filter.value===role(p))&&
        ('#'+p.floor+' '+byline(p)+' '+postText(p)).toLowerCase().includes(needle));
      const partial=after!=null?'，还有楼层未载入':'';
      add(results,'p','muted','在已载入的 '+rows.length+' 楼中找到 '+found.length+' 楼'+partial);
      for(const p of found){
        const row=button(results,'',()=>visit(p.floor),'mi-read-row');
        row.dataset.readFloor=p.floor;
        add(row,'strong','','#'+p.floor+' '+byline(p)+' · '+stamp(p.created_at).split(' ')[0]+(p.partial?' · 部分正文':''));
        const text=postText(p),start=needle?Math.max(0,text.toLowerCase().indexOf(needle)-16):0;
        add(row,'span','',(start?'…':'')+text.slice(start,start+84));
      }
      if(after!=null)button(results,paging?'正在载入…':'加载更多楼层',more,'mi-read-more').disabled=paging;
    }
    function directoryLabel(){
      const sup=after!=null?'，还有更多':'';
      directory.querySelector('summary').textContent='楼层目录 · 已载入 '+posts.size+' 楼'+sup;
    }
    function renderDirectory(){
      add(directory,'summary');
      directoryLabel();
      const tools=add(directory,'div','mi-read-tools');
      search.type='search';search.className='mi-reader-search';search.placeholder='搜正文、作者或 #楼号';
      search.setAttribute('aria-label','查找已载入的楼层');search.maxLength=140;
      filter.setAttribute('aria-label','按发言身份筛选');
      filter.add(new Option('全部身份',''));
      for(const name of [...roles.values(),'身份未知','不可见'])filter.add(new Option(name,name));
      tools.append(search,filter);directory.append(results);
      search.oninput=filter.onchange=list;
      list();
    }
    async function pageMore(){
      const page=await get({after,limit:50});
      if(page.next_after!=null&&page.next_after<=after)throw Error('分页没有前进');
      collect(page.posts);
      after=page.next_after;
    }
    async function more(e){
      if(e&&paging)return;
      paging=true;
      if(e)e.currentTarget.disabled=true;
      try{
        do{await pageMore()}while(!e&&after!=null&&posts.size<500);
        if(!active())return;
        paging=false;
        const previous=basis.scrollTop;
        const articleTop=depth();
        directoryLabel();list();renderContext();renderBasis();
        basis.scrollTop=previous;
        if(articleTop>0)material.scrollTop+=articleTop-depth();
        if(e)directory.querySelector('summary').focus();
      }catch(error){
        if(!active()||!survives(error,!e))return;
        paging=false;directoryLabel();list();renderContext();
      }
    }
    // How far the reader has scrolled into the text, whatever is open above it.
    const depth=()=>material.getBoundingClientRect().top-find('.mi-reader-article').getBoundingClientRect().top;
    async function visit(floor,revision,position,restoring=false){
      const id=++browse;
      if(!restoring)root.showReadTab('material');
      directory.open=false;
      if(showing===selected&&!restoring)home=depth();
      const box=find('.mi-reader-article');
      box.textContent='正在核对 #'+floor+'…';
      find('.mi-read-sections').disabled=true;
      material.scrollTop=0;
      try{
        const post=await floorData(floor,revision);
        if(id!==browse)return;
        find('.mi-read-sections').disabled=false;
        article(post,position);
        if(floor===selected&&!revision&&position==null&&!box.querySelector('mark'))material.scrollTop+=home-depth();
        if(!restoring)box.focus({preventScroll:true});
      }catch(error){
        if(id!==browse||!active())return;
        if(error.status!==404&&!survives(error,restoring,[floor,revision,position]))return;
        box.replaceChildren();
        add(box,'p','mi-read-warning',error.status===404?'没有可核对的 #'+floor+' 版本。':
          '暂时读不到 #'+floor+'，其他已载入的内容仍可查阅。').setAttribute('role','alert');
        if(error.status!==404)button(box,'重试',()=>visit(floor,revision,position));
        talk(box,query.topic_id,floor,'查看原帖 ↗');
        find('.mi-reader-home').disabled=false;
      }
    }
    function history(parent){
      if(!target.primary||meta.personal.available)return;
      const mine=items=>items?.find(o=>o.username===value.username&&(o.decision||o.note)&&!o.origin_week);
      const application=phase=>['pending','pre_review','submitted'].includes(phase);
      const relevant=phase=>phase===value.bucket||application(phase)&&application(value.bucket);
      // A supplement can close a round inside a period, and a pre-reviewed application
      // becomes a pending one. Both opinions are still mine. This row never compares.
      const previous=(state.records||[]).filter(r=>String(r.topic_id)===query.topic_id&&r.week<query.week).flatMap(r=>[
        {week:r.week,phase:r.phase,number:r.round_number||Infinity,floor:r.current_floor,own:mine(r.opinions)},
        ...(r.past_rounds||[]).map(old=>({week:r.week,phase:old.bucket||r.phase,number:Number(old.number),
          floor:old.opinion_bases?.[value.username]?.floor||old.floor,own:mine(old.items)}))
      ]).filter(r=>r.own&&relevant(r.phase)).sort((a,b)=>b.week.localeCompare(a.week)||b.number-a.number)[0];
      if(!previous)return;
      const own=previous.own;
      const box=add(parent,'details','mi-read-history');
      add(box,'summary','','我在 '+reviewWeekLabel(previous.week)+' 的历史意见 · '+voteLabel(own,'仅留言'));
      add(box,'p','pre-wrap',own.note||'没有留言');
      const line=add(box,'p','muted',(previous.phase==='pre_review'?'预审':'上期项目')+'记录，仅供参考。');
      if(valid(previous.floor)){
        line.append(' 当时记录到');jump(line,Number(previous.floor));
        if(selected>Number(previous.floor))line.append('，本次提交在 #'+selected+'。');
      }
    }
    async function load(){
      basis.textContent='核对本项依据…';material.textContent='读取提交材料…';
      try{
        meta=await get({limit:50});
        // The initial thread snapshot contains a *personal* comparison but
        // does not name its owner. Check the live identity before displaying it.
        // Follow-up requests carry the server's member-bound snapshot token.
        const params=new URLSearchParams({topic_id:query.topic_id,week:query.week});
        const fresh=await api('/api/meeting-items/opinions?'+params,{signal:signal.signal});
        if(!active())return;
        if(!currentSession()||fresh.username!==value.username)throw Object.assign(Error(),{sessionChanged:true});
        const current=targetFor(fresh,query.subject);
        if(!current||fresh.number!==value.number||fresh.materials?.version!==value.materials?.version||
           Boolean(fresh.closed)!==Boolean(value.closed)||Boolean(fresh.period_closed)!==Boolean(value.period_closed)||
           Boolean(current.item?.read_only)!==Boolean(target.item?.read_only)||
           (target.primary?fresh.material!==value.material:current.item.version!==target.item.version))
          throw Object.assign(Error(),{status:409});
        execution=fresh.execution;
        after=meta.next_after;collect(meta.posts);
        selected=Number(meta.evidence.target_floor)||target.floor;
        const priority=new Set([selected,kept?.pinned?.floor,...meta.evidence.items.filter(r=>r.topic_id===query.topic_id&&
          r.kind!=='lead').map(r=>r.floor)]);
        for(const floor of priority){
          if(valid(floor)&&!posts.has(floor)){
            try{collect([await floorData(floor)])}catch(error){if(error.status!==404)throw error}
          }
        }
        if(!active())return;
        const sameTarget=kept?.target?.floor===selected&&matches(kept.target,posts.get(selected));
        if(!sameTarget)opened.clear();
        if(kept?.again&&!sameTarget)throw Object.assign(Error(),{status:409});
        if(kept?.pinned&&matches(kept.pinned,posts.get(kept.pinned.floor)))pinned=posts.get(kept.pinned.floor);
        if(kept?.pinned&&!pinned)toast('固定对照的 #'+kept.pinned.floor+' 已有变化，请重新选择。');
        paging=after!=null&&posts.size<500;
        references=window.SparkReferences?.mount({root,meta,query,target,value,posts,get,visit,
          active:()=>active()&&currentSession(),survives,signal:signal.signal,refreshEditor,postText,
          resolve:id=>targetFor(value,id)?.resolved});
        renderBasis();material.replaceChildren();
        const bar=add(material,'div','mi-read-bar');
        const back=button(bar,'回到本次 #'+selected,()=>{search.value='';visit(selected)},'mi-reader-home');
        back.hidden=!valid(selected);
        directory.className='mi-directory';
        bar.append(directory);renderDirectory();
        add(bar,'select','mi-read-sections').setAttribute('aria-label','段落定位');
        if(meta.stale||!meta.complete||!meta.available){
          const gaps=(meta.gaps||[]).map(([a,b])=>a===b?'#'+a:'#'+a+'–'+b);
          add(material,'p','mi-read-warning',[
            meta.stale?'归档可能已过期':'仅展示已收录的材料',
            stamp(meta.observed_at),gaps.length?'楼号不连续 '+gaps.join('、'):'',
            meta.restricted?meta.restricted+' 楼不可见':''
          ].filter(Boolean).join(' · '));
        }
        history(material);changes(material);
        const verified=meta.evidence.items.some(r=>r.kind==='current_submission'&&r.subject===query.subject&&
          r.topic_id===query.topic_id&&r.floor===selected&&matches(r,posts.get(selected)));
        if(!verified&&posts.size)add(material,'p','mi-read-warning','尚未核实该楼与本轮材料的对应关系，请对照原帖。');
        add(material,'p','mi-reader-later').hidden=true;
        const box=add(material,'article','mi-reader-article');box.tabIndex=-1;
        const check=[...root.querySelectorAll('.mi-period button')].find(b=>b.textContent==='检查本项目更新');
        if(!posts.size){
          find('.mi-read-sections').disabled=true;
          add(box,'p','','工作台还没有收录这个帖子的正文。采集后会在这里显示。');
          if(check)button(box,'检查本项目更新',()=>check.click());
          else add(box,'p','muted','可请联络员核对本项目的采集情况。');
          talk(box,query.topic_id,selected,'先看原帖 ↗');
        }else if(posts.has(selected))article(posts.get(selected));
        else{
          find('.mi-read-sections').disabled=true;
          add(box,'p','muted',valid(selected)?'未收录本次提交 #'+selected+'，请回原帖核对。':'本事项没有明确楼层，请查阅楼层目录。');
          talk(box,query.topic_id,selected,'打开原楼 ↗');
        }
        add(material,'div','mi-reader-context');renderContext();
        blocked=false;refreshEditor();
        // Show the target first. Bound the background scan even for very long topics.
        if(paging)more()
        if(sameTarget){
          home=kept.home;
          if(kept.then)await visit(...kept.then,true);
          else if(kept.showing!==selected)await visit(kept.showing,null,null,true);
          if(!active()||blocked)return;
          basis.scrollTop=kept.basis;
          if(!kept.then)material.scrollTop=kept.material;
        }
      }catch(error){if(active())fail(error)}
    }
    load();
    return {stop:()=>signal.abort(),fail,place,blocked:()=>blocked||!currentSession(),
      patch:()=>references?.patch(),discard:()=>references?.discard()};
  }

  let active;
  function close(restore=true){active?.close(restore)}
  function openNext(topic,week){active?.openNext(String(topic),week)}
  function detach(){close(false);active?.button.remove();active=null}
  function choice(value,id,optional){
    const target=targetFor(value,id);
    const items=target.primary?value.items:target.item.items;
    const own=items?.find(i=>i.username===value.username&&!i.original_kind);
    const pending=row=>row.username===value.username&&row.decision&&row.needs_review;
    const review=own?.needs_review||target.item?.merged_reviews?.some(pending)||target.item?.items?.some(pending)||
      target.primary&&(pendingPrimaryReview(value)||own?.decision&&(value.suspended||own.origin_week&&value.warning));
    // Match the server's request categories. A question or a request waiting
    // for the applicant is not a missing vote.
    const part={milestone:'review',final:'review',scope:'change',extension:'change'}[target.kind]||target.kind;
    const state=value.execution?.review_items?.find(r=>Number(r.floor)===target.floor)?.matters?.[part];
    const canVote=target.primary?value.can_vote:value.matters.can_vote;
    const readonly=(!target.primary&&target.item?.read_only)||value.closed||value.period_closed;
    const waiting=!target.primary&&(state==='waiting'||state==='handled');
    const required=canVote&&!readonly&&!waiting&&target.kind!=='question'&&
      (review||!own?.decision&&!(target.primary&&optional));
    const status=readonly?'只读':waiting?(state==='waiting'?'待补件':'已处理'):review?'待复核':
      target.kind==='question'&&state==='open'?(own?.note?'待处理 · 已留言':'待处理 · 可留言'):
      own?.decision?'已表态':required?(own?.note?'已留言，待表态':'待表态'):own?.note?'已留言':
      target.kind==='question'||!canVote?'可留言':'可选';
    return {id,label:target.label,status,required,review};
  }
  function bind(pane,section,topic,week,openMatter,refreshEditor){
    if(!valid(topic)||isGuest()||state.session?.committee_member===false||pane.dataset.fromReview==='true')return;
    const opener=button(miDetailHeader.querySelector('.actions'),'展开评审',expand,'mi-expand-review');
    opener.disabled=true;
    const session={...state.session};
    let root,value,reader,busy,restore,marker,subject='primary',write,inline,originalPlace,todo,last='';
    let choices=[],requested=false,initial=true;
    const speaking=()=>globalThis.SparkVoice?.busy?.()||section.querySelector('.spark-voice[data-state="on"]');
    function openNext(id,period){
      if(id!==String(topic)||period!==week||!opener.isConnected||active?.button!==opener)return;
      requested=true;
      if(!busy&&value)expand();
    }
    function lock(flag,loaded){
      busy=flag||!loaded;opener.disabled=busy;
      if(!busy&&value&&!root&&requested&&active?.button===opener)expand();
      if(!root)return;
      todo.inert=busy;
      root.querySelector('.mi-reader-reload').disabled=flag;
      inline.inert=flag;
      const submit=inline.querySelector('[type=submit]');
      if(!loaded&&submit)submit.disabled=true;
    }
    function choose(id,writeMode=true){
      if(!root)return false;
      if(id&&id!==subject){
        if(busy||speaking()){
          toast('请先结束语音输入或等当前操作完成。');
          return true;
        }
        subject=id;
        display();
      }
      if(writeMode&&id)root.showReadTab('write');
      todo.querySelector('[aria-pressed=true]')?.focus({preventScroll:true});
      return true;
    }
    // Delegate to the existing controls. They own permissions, version checks
    // and confirmation, and are replaced whenever the editor reloads.
    function projectActions(){
      const box=root.querySelector('.mi-read-actions');
      const commands=[...section.querySelectorAll('.mi-period button,.mi-matters>button,.mi-restart:not([hidden])')];
      box.hidden=!commands.length;
      const check=root.querySelector('.mi-read-check');
      check.replaceChildren();
      if(subject!=='primary'&&value.topic_check)appendMaterialCheck(check,topic,value.topic_check);
      const list=box.querySelector('div');
      list.replaceChildren();
      for(const source of commands){
        const command=button(list,source.textContent,()=>{
          if(busy||!source.isConnected||source.disabled)return;
          if(speaking())return toast('请先结束语音输入。');
          box.open=false;
          source.click();
        });
        command.disabled=source.disabled;
      }
    }
    function status(message,nearActions){
      if(root)root.querySelector('.mi-read-message').textContent=nearActions||subject!=='primary'?message:'';
    }
    function resetEditor(){
      marker?.();marker=null;
      inline.replaceChildren();
      const target=targetFor(value,subject);
      section.hidden=!target?.primary;
      inline.hidden=Boolean(target?.primary);
      if(!target){
        reader=null;
        add(inline,'p','mi-read-warning','此事项已移出本轮，请重新选择。原草稿保留在对应事项下。');
      }else if(!target.primary){
        marker=openMatter(target.item,inline);
        if(!marker)add(inline,'p','muted','此事项当前只供查阅。');
        const old=section.querySelector('.mi-previous-drafts');
        if(old){
          const draft=section.querySelector('.mi-matter[data-matter="'+CSS.escape(subject)+'"] .mi-recover-matter');
          if(draft){
            inline.prepend(button(inline,draft.textContent,()=>{
              // Restoring the already selected item does not fire a subject change.
              draft.click();
              if(!draft.isConnected)display();
            },'mi-read-link'));
          }else{
            button(inline,'查看未沿用的草稿',()=>{
              choose('primary');old.open=true;old.scrollIntoView({block:'nearest'});
            },'mi-read-link');
          }
        }
        const notes=target.item.items||[];
        if(notes.length){
          const history=add(inline,'details');
          add(history,'summary','','本项已有意见 · '+notes.length);
          for(const note of notes)add(history,'p','pre-wrap',[note.username,note.needs_review?'待复核':'',
            note.decision||'仅留言',paymentSuggestionLabel(note),note.note].filter(Boolean).join(' · '));
        }
      }
      write.scrollTop=0;
    }
    function receiptFor(id){return root&&id===subject?inline:null}
    function display(){
      // The same matter in the same round keeps its reading position, for example after a submission.
      const target=targetFor(value,subject);
      const same=JSON.stringify([topic,week,value.username,subject,target?.resolved,target?.floor,value.number]);
      const kept=same===last?reader?.place():null;
      last=same;
      reader?.stop();
      projectActions();
      root.querySelector('.mi-read-message').textContent='';
      const label=root.querySelector('.mi-reader-prompt');
      const ask=target?.kind==='pending'&&target.floor>1?'submitted':target?.kind;
      label.textContent=target?prompts[ask]||'核对事项与原帖后再评审。':'此事项已变化，请重新选择。';
      for(const b of todo.children)b.setAttribute('aria-pressed',String(b.dataset.subject===subject));
      const selected=todo.querySelector('[aria-pressed=true]');
      if(selected){
        const y=selected.getBoundingClientRect().top-todo.getBoundingClientRect().top;
        const x=selected.getBoundingClientRect().left-todo.getBoundingClientRect().left;
        todo.scrollTop+=Math.min(0,y)+Math.max(0,y+selected.offsetHeight-todo.clientHeight);
        todo.scrollLeft+=Math.min(0,x)+Math.max(0,x+selected.offsetWidth-todo.clientWidth);
      }
      resetEditor();
      const read=at=>{reader=readThread(root,{topic_id:topic,week,subject},target,value,at,read,refreshEditor)};
      if(target)read(kept);
      else{
        root.querySelector('.mi-reader-material').replaceChildren();
        root.querySelector('.mi-reader-basis').replaceChildren();
      }
    }
    // Name what is left after a submission. Never switch by itself.
    function next(parent){
      if(!root||!parent)return false;
      const other=choices.find(row=>row.required&&row.id!==subject);
      if(other)button(parent,'下一项：'+other.label,()=>choose(other.id),'primary');
      else if(!choices.some(row=>row.required))button(parent,'回到待办',()=>switchView('overview'));
      return true;
    }
    function update(next){
      value=next;
      if(!root)return;
      todo.replaceChildren();
      const others=(value.matters?.items||[]).filter(i=>!i.primary);
      choices=['primary',...others.map(i=>i.id)].map(id=>choice(value,id,pane.dataset.reviewOptional==='true'));
      if(initial){
        initial=false;
        const first=choices.find(row=>row.id!=='primary'&&row.required);
        const routine=targetFor(value,'primary').kind==='progress'&&!choices[0].review;
        const draft=section.querySelector('.mi-opinion-status')?.textContent==='尚未提交';
        if(first&&!speaking()&&!draft&&(pane.dataset.reviewOptional==='true'||routine))subject=first.id;
      }
      for(const row of choices){
        const b=button(todo,'',()=>choose(row.id,false));
        b.dataset.subject=row.id;
        add(b,'strong','',row.label);
        add(b,'span',row.required?'mi-read-open':'',row.status);
      }
      root.querySelector('.mi-reader-period').textContent='#'+topic+' · '+reviewWeekLabel(week)+' · 第 '+value.number+' 轮';
      display();
    }
    function collapse(focus){
      requested=false;
      if(!root)return;
      reader?.stop();reader=null;last='';
      marker?.();marker=null;
      section.hidden=false;originalPlace.replaceWith(section);
      document.removeEventListener('keydown',escape);
      root.remove();root=null;
      if(focus){
        restore();
        opener.focus({preventScroll:true});
      }
      refreshEditor();
    }
    function escape(e){
      // Esc in a field belongs to the field. It must not take the reading place away.
      if(e.target.closest?.('input,textarea,select'))return;
      if(e.key==='Escape'&&!e.isComposing&&!document.querySelector('dialog[open]')&&!e.defaultPrevented){
        e.preventDefault();collapse(true);
      }
    }
    function expand(){
      requested=false;
      if(root||busy||!value||!section.isConnected||miDetailWindow||miDetailFloat.disabled||
         !pane.closest('#view-meeting-items.active')||active?.button!==opener)return;
      if(globalThis.SparkMeeting?.joinedHere?.())return toast('正在跟随会议，请使用当前会议详情。');
      if(!sameSessionIdentity(session,state.session)||forumMember(session)!==value.username)
        return toast('登录身份已变化，请刷新工作台。',true);
      const positions=[document.scrollingElement,document.querySelector('main'),miDetailPanel,...document.querySelectorAll('.mi-list')]
        .map(el=>[el,el.scrollTop]);
      restore=()=>{for(const [el,y] of positions)el.scrollTop=y};
      originalPlace=document.createComment('meeting editor');
      section.before(originalPlace);
      root=add(pane,'section','mi-reader');
      root.setAttribute('aria-label','对照评审');
      root.innerHTML='<div class="mi-reader-top"><button type="button" class="mi-reader-close">收起评审</button>'+
        '<div class="mi-reader-heading"><h2></h2><span class="mi-reader-period"></span></div>'+
        '<button type="button" class="mi-reader-size" aria-label="放大正文" aria-pressed="false">大字</button>'+
        '<button type="button" class="mi-reader-reload">刷新意见</button></div>'+
        '<div class="mi-reader-todo" role="group" aria-label="本项目的评审事项"></div>'+
        '<div class="mi-reader-prompt"></div><div class="mi-read-tabs" role="group" aria-label="阅读区域"></div>'+
        '<div class="mi-read-grid"><section class="mi-read-col" data-tab="basis"><h3>评审依据</h3><div class="mi-reader-basis"></div></section>'+
        '<section class="mi-read-col" data-tab="material"><h3>本次材料</h3><div class="mi-reader-material"></div></section>'+
        '<section class="mi-read-col" data-tab="write"><h3>我的意见</h3><div class="mi-reader-write"></div></section></div>';
      const title=root.querySelector('h2');
      title.textContent=miDetailTitle.textContent||'项目 #'+topic;
      title.title=title.textContent;
      const closeButton=root.querySelector('.mi-reader-close');
      closeButton.onclick=()=>collapse(true);
      // More than fifty links and buttons come before the editor.
      const skip=button(closeButton.parentElement,'跳到我的意见',()=>{
        root.showReadTab('write');
        [...write.querySelectorAll('textarea')].find(e=>e.offsetWidth)?.focus();
      },'mi-reader-skip');
      closeButton.after(skip);
      todo=root.querySelector('.mi-reader-todo');
      const size=root.querySelector('.mi-reader-size');
      size.onclick=()=>size.setAttribute('aria-pressed',String(root.classList.toggle('mi-read-large')));
      root.querySelector('.mi-reader-reload').onclick=()=>section.querySelector('.mi-reload-opinions').click();
      const tabs=root.querySelector('.mi-read-tabs');
      root.showReadTab=tab=>{
        root.dataset.tab=tab;
        if(tab!=='write')root.dataset.read=tab;
        for(const b of tabs.querySelectorAll('button[data-tab]'))b.setAttribute('aria-pressed',String(b.dataset.tab===tab));
      };
      for(const [key,name] of [['basis','依据'],['material','材料'],['write','我的意见']]){
        button(tabs,name,()=>root.showReadTab(key)).dataset.tab=key;
      }
      write=root.querySelector('.mi-reader-write');
      const actions=add(write,'details','mi-read-actions');
      add(actions,'summary','','项目操作');
      add(actions,'div');
      actions.ontoggle=()=>{if(root&&actions.open)projectActions()};
      add(write,'p','mi-read-status mi-read-check');
      add(write,'p','mi-read-message mi-read-status').setAttribute('role','status');
      inline=add(write,'div','mi-read-independent');
      write.append(section);
      root.showReadTab('material');
      // Never let a read mismatch silently become an acknowledgement.
      function protect(event){
        if(event.type==='click'&&!event.target.closest('.mi-save-opinion,.mi-withdraw,[type=submit]'))return;
        if(busy||reader?.blocked()){
          event.preventDefault();event.stopPropagation();
          toast('请先核对本次材料。载入失败时可刷新意见，或收起评审回到原详情。',true);
        }
      }
      write.addEventListener('click',protect,true);
      write.addEventListener('submit',protect,true);
      document.addEventListener('keydown',escape);
      miDetailPanel.scrollTop=0;
      update(value);
      closeButton.focus({preventScroll:true});
    }
    active={button:opener,close:collapse,openNext};
    function draftKey(id,record=value){
      const target=record&&targetFor(record,id);
      if(target)return window.SparkReferences?.key(record,topic,week,id,target.resolved);
    }
    // A quotation supports an opinion. It never holds back a vote or a note that
    // is written where the source is not on screen: detail page, floating window
    // or meeting. The draft stays for the next time the reader is open.
    const opened=id=>Boolean(root&&subject===id&&reader&&!reader.blocked());
    const drafted=(id,record)=>Boolean(window.SparkReferences?.pending(draftKey(id,record)));
    const pending=id=>opened(id)&&drafted(id);
    function referencePatch(id){
      if(!root||subject!==id||!drafted(id))return;
      return opened(id)?reader.patch()??null:null;
    }
    const referencesLeft=id=>(!root||subject!==id)&&drafted(id)?
      '有引用尚未提交。这里只提交表态和留言，引用请展开评审后随留言补交。':'';
    function discardReferences(id){
      if(opened(id))reader.discard();
      else window.SparkReferences?.drop(draftKey(id));
    }
    return {lock,choose,next,resetEditor:display,update,receiptFor,status,failed:error=>reader?.fail(error),
      drafted,pending,referencePatch,referencesLeft,discardReferences};
  }
  return {bind,close,detach,openNext};
})();
