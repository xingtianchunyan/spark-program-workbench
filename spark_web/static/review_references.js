/* Attach archive locations, never quoted prose, to the existing opinion transaction. */
window.SparkReferences=(()=>{
  'use strict';
  const prefix='spark.references.v1:',fallback=new Map(),submitted=new WeakMap();
  const hash=s=>typeof s==='string'&&/^[a-f0-9]{64}$/.test(s);
  function scope(){
    const s=state?.session;
    return prefix+JSON.stringify([s?.username,s?.draft_identity?.account,forumMember(s)])+':';
  }
  const key=(v,topic,week,id,subject)=>scope()+JSON.stringify([v.username,String(topic),week,v.number,id,subject]);
  function read(id){
    if(!id)return;
    if(fallback.has(id))return fallback.get(id);
    try{return JSON.parse(sessionStorage.getItem(id))}catch{}
  }
  function write(id,data){
    try{
      if(data)sessionStorage.setItem(id,JSON.stringify(data));
      else sessionStorage.removeItem(id);
      fallback.delete(id);
    }catch{fallback.set(id,data)}
    OpinionDrafts.syncMarkers();
  }
  function keys(){
    const ids=new Set(fallback.keys());
    try{for(const id of Object.keys(sessionStorage))if(id.startsWith(prefix))ids.add(id)}catch{}
    return [...ids].filter(id=>id.startsWith(scope())&&read(id));
  }
  function entries(){
    const start=scope().length;
    return keys().flatMap(id=>{
      try{
        const [member,topic,week,round,subject,resolved]=JSON.parse(id.slice(start));
        return [{id,member,topic,week,round,subject,resolved}];
      }catch{return []}
    });
  }
  function saved(refs){
    const ticket=submitted.get(refs);
    if(ticket&&JSON.stringify(read(ticket.id))===ticket.draft)write(ticket.id,null);
  }
  function add(parent,tag,cls,text){
    const child=document.createElement(tag);
    if(cls)child.className=cls;
    if(text)child.textContent=text;
    parent.append(child);
    return child;
  }
  function action(parent,cls,label,handler){
    const b=add(parent,'button',cls,label);
    b.type='button';b.onclick=handler;
    return b;
  }
  const locator=({topic_id,post_id,floor,revision,start,end})=>({topic_id,post_id,floor,revision,start,end});
  const same=(a,b)=>JSON.stringify(locator(a))===JSON.stringify(locator(b));
  // The reader collapses blank lines. Preserve both boundaries in the original
  // string, including a selection spanning the collapsed run and any emoji.
  function rawOffset(raw,at){
    let delta=0;
    for(const match of raw.matchAll(/\n(?:[^\S\n]*\n){2,}/g)){
      if(match.index+2>at+delta)break;
      delta+=match[0].length-2;
    }
    return at+delta;
  }
  function mount({root,meta,query,target,value,posts,get,visit,active,survives,signal,refreshEditor,postText,resolve}){
    const id=key(value,query.topic_id,query.week,query.subject,target.resolved);
    const writeCol=root.querySelector('.mi-reader-write');
    const editor=writeCol.querySelector(target.primary?'.mi-own-opinion':'.mi-reader-inline textarea');
    const panel=add(writeCol,'section','mi-ref-panel');
    panel.setAttribute('aria-label','意见引用');
    editor?.closest('label')?.nextElementSibling?.after(panel);
    const prompt=root.querySelector('.mi-reader-prompt');
    const tools=add(root,'div','mi-ref-tools');
    prompt.after(tools);tools.hidden=true;
    const sources=new WeakMap();
    let dialog;
    signal.addEventListener('abort',()=>{
      dialog?.remove();panel.remove();tools.remove();prompt.hidden=false;
    },{once:true});
    const enabled=()=>active()&&!writeCol.inert&&!root.querySelector('.mi-reader-todo').inert;
    const caps=meta.reference_capabilities,token=meta.reference_context;
    const available=caps?.schema==='spark.review.references.v1'&&caps.offsets==='unicode_code_points'&&
      hash(token)&&Array.isArray(meta.reference_reviews)&&Array.isArray(meta.reference_history);
    // A running meeting makes independent matters read-only. The main opinion can
    // still be submitted, so its citations must not hold it back.
    const writable=available&&editor&&!editor.readOnly&&!value.closed&&!value.period_closed&&
      (target.primary||!target.item?.read_only);
    const max=Math.min(12,caps?.max_items||12),limit=Math.min(1000,caps?.max_length||1000);
    const reviews=available?meta.reference_reviews:[];
    const own=reviews.find(r=>r.username===value.username)?.references||[];
    const others=reviews.filter(r=>r.username!==value.username&&r.references?.length);
    const history=available?meta.reference_history:[];
    const initial=()=>own.map((_,index)=>index);
    let draft=read(id);
    // A note-only edit creates a new reference record, even when all the
    // excerpts and confirmations are untouched. Never match hidden sources.
    const base=own.map(ref=>({...locator(ref),status:ref.status,
      current:ref.current_revision,confirmed:Boolean(ref.confirmed)}));
    const visible=ref=>valid(ref)&&(ref.status==='current'||ref.status==='changed'&&hash(ref.current));
    if(writable&&draft?.context!==token&&draft?.base?.every(visible)&&base.every(visible)){
      const wanted=draft.rows.map(row=>Number.isInteger(row)?draft.base[row]:row);
      const saved=wanted.length===base.length&&wanted.every((ref,i)=>valid(ref)&&same(ref,base[i]));
      const confirmed=(draft.confirmed||[]).every(([i,revision])=>{
        const ref=base[draft.rows.indexOf(i)];
        return ref?.confirmed&&ref.current===revision;
      });
      if(saved&&confirmed)write(id,draft=null);
      else if(JSON.stringify(draft.base)===JSON.stringify(base))write(id,draft={...draft,context:token});
    }
    let conflict=Boolean(draft&&(!writable||draft.context!==token));
    let rows=conflict?initial():draft?.rows||initial();
    const checks=new Map(),resolved=new Map(),marks=[];
    function valid(item){
      return item?.topic_id===query.topic_id&&Number.isSafeInteger(item.post_id)&&item.post_id>0&&
        Number.isSafeInteger(item.floor)&&item.floor>0&&hash(item.revision)&&Number.isSafeInteger(item.start)&&
        Number.isSafeInteger(item.end)&&item.start>=0&&item.end>item.start&&item.end-item.start<=limit;
    }
    function canQuote(post){
      return post&&writable&&meta.source==='forum_intake'&&!meta.stale&&!post.restricted&&!post.partial&&
        post.username&&post.text&&Number.isSafeInteger(post.post_id)&&post.post_id>0&&hash(post.revision)&&
        (!post.current_revision||post.revision===post.current_revision);
    }
    function rowData(row){
      return Number.isInteger(row)?own[row]:resolved.get(row);
    }
    function update(){
      const unchanged=rows.length===own.length&&rows.every((row,i)=>row===i)&&!checks.size;
      draft=unchanged?null:{context:token,base,rows,confirmed:[...checks]};
      write(id,draft);
      render();refreshEditor();
    }
    function discard(){
      if(!active())return;
      conflict=false;rows=initial();checks.clear();resolved.clear();update();
    }
    // Only an excerpt that still occurs exactly once has an unambiguous place.
    function locate(post,text){
      if(!post||!canQuote(post))return;
      const at=post.text.indexOf(text);
      if(at<0||post.text.indexOf(text,at+1)>=0)return;
      const start=Array.from(post.text.slice(0,at)).length;
      return {topic_id:query.topic_id,post_id:post.post_id,floor:post.floor,revision:post.revision,
        start,end:start+Array.from(text).length};
    }
    const matter=(id,resolved=id)=>{
      const found=value.matters?.items?.find(item=>item.id===id),floor=found?.floor||parseInt(resolved,10);
      return (id==='primary'?'主事项':found?found.label:'独立事项')+(floor?' · #'+floor:'');
    };
    function go(ref){
      if(active())visit(ref.floor,ref.revision,{start:ref.start,end:ref.end});
    }
    function item(parent,ref,person,checked=false){
      const block=add(parent,'div','mi-ref-item');
      if(!valid(ref)||!['current','changed','outdated'].includes(ref.status)){
        add(block,'span','muted',person+' · 来源当前不可见，无法核对。');
        return block;
      }
      const line=add(block,'div','mi-ref-byline');
      const source='#'+ref.floor+' @'+ref.username;
      action(line,'mi-read-link mi-ref-return',source,()=>go(ref)).title=source+' · 回到引用位置';
      const post=posts.get(ref.floor);
      if(post&&!post.restricted&&post.text&&post.post_id===ref.post_id&&post.revision===ref.revision){
        const n=Array.from(post.text).slice(0,ref.start).join('').split('\n').length;
        add(line,'span','muted','第 '+n+' 行');
      }
      if(ref.status==='changed')add(line,'span','mi-ref-warning',ref.confirmed?'原文已改 · 已核对':
        checked?'已核对 · 待提交':'原文已改 · 引用待核');
      if(ref.status==='outdated')add(line,'span','mi-ref-warning','原文已改 · '+(ref.next?'请核对当前上下文':'请重新选取'));
      line.append(miFloorLink(query.topic_id,ref.floor,'原楼 ↗'));
      const quote=add(block,'blockquote');
      if(ref.status==='current'&&parent.classList.contains('mi-ref-own')){
        block.classList.add('mi-ref-compact');
        const expand=action(quote,'mi-ref-expand',ref.text,()=>{
          const open=block.classList.toggle('mi-ref-open');
          expand.setAttribute('aria-expanded',String(open));
          expand.title=open?'收起引文':'展开引文';
        });
        expand.setAttribute('aria-expanded','false');
        expand.title='展开引文';
      }else quote.textContent=ref.text;
      return block;
    }
    function feedback(message){
      if(dialog?.open){
        dialog.querySelector('.mi-ref-notice').textContent=message;
        return;
      }
      toast(message,true);
      const note=panel.querySelector('.mi-ref-notice');
      if(note){note.classList.add('mi-ref-warning');note.textContent=message}
    }
    // Historical text comes only from a new server response, never from storage.
    async function inspect(block,ref,index){
      if(!enabled())return;
      const check=block.querySelector('.mi-ref-check');
      check.disabled=true;
      try{
        const page=await get({floor:ref.floor});
        if(!active()||!block.isConnected)return;
        const post=page.posts[0];
        if(!canQuote(post)||page.posts.length!==1||post.floor!==ref.floor||post.post_id!==ref.post_id||
            post.revision!==ref.current_revision)throw Object.assign(Error(),{status:409});
        check.remove();
        const here=add(block,'div','mi-ref-inspect');
        add(here,'strong','','当前原文 · #'+post.floor+' @'+post.username);
        const at=post.text.indexOf(ref.text),unique=locate(post,ref.text);
        add(here,'div',unique?'muted':'mi-ref-warning',unique?'这段引文仍在当前原文中。':
          at<0?'当前原文里找不到这段引文。':'这段文字在当前原文中出现多次，请核对上下文。');
        const text=add(here,'p','',unique?post.text.slice(0,at):post.text);
        if(unique){
          const mark=add(text,'mark','',ref.text);
          text.append(post.text.slice(at+ref.text.length));
          text.scrollTop+=mark.getBoundingClientRect().top-text.getBoundingClientRect().top-20;
        }
        action(block,'mi-ref-confirm','已核对，保留原引文',()=>{
          if(!enabled()||!block.isConnected)return;
          checks.set(index,post.revision);update();
        });
      }catch(error){
        if(!active())return;
        if(!survives(error,false))return;
        check.disabled=false;feedback('暂时无法核对当前原文，请重试。');
      }
    }
    function render(){
      panel.replaceChildren();
      // Within a round a newer report, a merge or a dismissed question can also
      // take a matter away from its draft.
      const past=entries().filter(r=>r.member===value.username&&r.topic===query.topic_id&&
        (r.week<query.week||r.week===query.week&&(r.round<value.number||
          r.round===value.number&&resolve(r.subject)!==r.resolved)));
      panel.hidden=!rows.length&&!draft&&!others.length&&!history.length&&!marks.length&&!past.length;
      if(panel.hidden)return;
      const mine=add(panel,'div','mi-ref-own');
      if(rows.length||draft){
        add(mine,'strong','',conflict?'我的引用 · 草稿保留':draft?'我的引用 · 未提交':'我的引用 · 已保存');
        if(rows.length)add(mine,'span','muted',' · '+rows.length+' 段');
        if(draft){
          action(mine,'mi-ref-revert mi-read-link','撤销引用修改',discard);
          if(fallback.has(id))add(mine,'p','mi-ref-warning','只在本页暂存，刷新前请先提交。');
        }
        if(conflict)add(mine,'p','mi-ref-warning',writable?
          '引用版本已变化。下方是已保存记录，请核对后撤销本页引用修改，再重新选取。意见文字会保留。':
          '引用草稿仍保留，当前暂不可修改。若正在开会，请会后刷新再补交。');
        if(!rows.length&&!conflict)add(mine,'p','muted','提交意见时移除全部引用，保留历史关联。');
        for(const row of rows){
          const ref=rowData(row),block=item(mine,ref,'我的引用',checks.has(row));
          if(!writable||conflict)continue;
          if(ref?.status==='changed'&&Number.isInteger(row)){
            if(checks.get(row)===ref.current_revision||ref.confirmed)
              add(block,'span','muted','保留原版本');
            else action(block,'mi-ref-check','核对当前原文',()=>inspect(block,ref,row));
          }
          if(ref?.next){
            const {next}=ref,chars=Array.from(ref.currentText);
            const context=add(block,'div','mi-ref-inspect');
            add(context,'strong','','当前原文节选');
            const excerpt=add(context,'p','',chars.slice(Math.max(0,next.start-50),next.start).join(''));
            add(excerpt,'mark','',ref.text);
            excerpt.append(chars.slice(next.end,next.end+50).join(''));
            action(block,'mi-ref-check','改引当前原文',()=>{
              if(!enabled()||!block.isConnected)return;
              if(rows.some(r=>same(rowData(r)||{},next)))return feedback('这段原文已经引用，请移除旧选段。');
              rows[rows.indexOf(row)]=next;
              resolved.set(next,{...next,text:ref.text,username:ref.username,status:'current'});update();
            });
          }
          action(block.querySelector('.mi-ref-byline')||block,'mi-ref-remove mi-read-link','移除',()=>{
            if(!enabled())return;
            rows=rows.filter(r=>r!==row);checks.delete(row);update();
          });
        }
        add(mine,'p','mi-ref-notice').setAttribute('role','status');
      }
      for(const ref of marks){
        const block=item(panel,ref,'本页标记');
        add(block,'p','muted','仅供本页查看，不随意见提交。');
        action(block,'mi-read-link','取消标记',()=>{marks.splice(marks.indexOf(ref),1);render()});
      }
      if(past.length){
        const box=add(panel,'details','mi-ref-past');
        add(box,'summary','','未沿用的引用草稿 · '+past.length);
        add(box,'p','muted','这些引用对应的轮次或事项已变化，不会提交。需要时请在当前材料中重新选取。');
        for(const prior of past){
          const entry=add(box,'div','',prior.week+' · 第 '+prior.round+' 轮 · '+
            matter(prior.subject,prior.resolved));
          action(entry,'mi-read-link','丢弃旧引用修改',()=>{
            if(!enabled()||!confirm('只丢弃这份未提交的引用修改？已写文字和已保存的意见不受影响。'))return;
            write(prior.id,null);render();
          });
        }
      }
      if(others.length){
        const box=add(panel,'details','mi-ref-others');
        add(box,'summary','','其他委员的引用 · '+others.length+' 人');
        for(const review of others){
          add(box,'strong','',review.username+' 引用');
          for(const ref of review.references)item(box,ref,review.username);
        }
      }
      if(history.length){
        const box=add(panel,'details','mi-ref-history');
        add(box,'summary','','历史引用 · '+history.length+' 条');
        for(const row of history){
          const entry=add(box,'div','');
          const label=row.username+' · 第 '+row.number+' 轮 · '+(row.primary?'主事项':matter(row.subject))+' · '+fmtDate(row.updated_at);
          const b=action(entry,'mi-read-link',label,async()=>{
            if(!active()||!hash(row.id))return;
            b.disabled=true;
            try{
              const {reference_record:saved}=await get({reference_revision:row.id,limit:1});
              if(!active()||!entry.isConnected)return;
              if(saved.username!==row.username||saved.subject!==row.subject||saved.number!==row.number)
                throw Object.assign(Error(),{status:409});
              if(!saved.references.length)add(entry,'p','muted','当时没有引用');
              for(const ref of saved.references)item(entry,ref,row.username);
            }catch(error){
              if(!active()||!survives(error,false))return;
              b.disabled=false;feedback('历史引用读取失败，请重试。');
            }
          });
        }
      }
    }
    function attach(post,start,end,quote){
      if(!enabled())return;
      const until=Array.from(post.text.slice(start,end));
      if(!until.join('').trim()||until.length>limit)return feedback('请选择 1 至 '+limit+' 个字符。');
      const from=Array.from(post.text.slice(0,start)).length;
      const ref={topic_id:query.topic_id,post_id:post.post_id,floor:post.floor,revision:post.revision,start:from,end:from+until.length};
      const view={...ref,text:until.join(''),username:post.username,status:'current'};
      if(quote){
        if(!canQuote(post)||!valid(ref)||conflict)return feedback('请先核对引用和原文版本。');
        if(rows.length>=max)return feedback('每条意见最多引用 '+max+' 段。');
        if(rows.some(row=>same(rowData(row)||{},ref)))return feedback('这段原文已经引用。');
        rows.push(ref);resolved.set(ref,view);update();
      }else{
        if(marks.length>=12)return feedback('请先取消部分本页标记。');
        marks.push(view);render();
      }
      document.getSelection()?.removeAllRanges();hide();
      dialog?.close();
      root.showReadTab('write');
      if(quote){
        panel.querySelector('.mi-ref-notice').textContent='已添加 #'+post.floor+' 选段，随本项意见提交。';
        editor.focus({preventScroll:true});
        editor.scrollIntoView({block:'start'});
      }else panel.scrollIntoView({block:'nearest'});
    }
    function hide(){tools.hidden=true;prompt.hidden=false}
    // Next to the text for a mouse. A touch selection brings its own menu, so
    // the bar stays in the fixed line above the columns there.
    let chosen;
    function place(){
      const near=chosen&&root.clientWidth>700&&matchMedia('(pointer:fine)').matches;
      tools.classList.toggle('mi-ref-near',Boolean(near));prompt.hidden=!near;
      if(!near)return;
      const frame=root.getBoundingClientRect(),lines=chosen.getClientRects();
      if(!lines.length)return;
      const first=lines[0],last=lines[lines.length-1],below=last.bottom+6;
      const top=below+tools.offsetHeight<frame.bottom?below:Math.min(first.top-6,frame.bottom)-tools.offsetHeight;
      tools.style.top=Math.max(0,top-frame.top)+'px';
      tools.style.left=Math.max(0,Math.min(last.left,frame.right-tools.offsetWidth-8)-frame.left)+'px';
    }
    root.addEventListener('scroll',()=>{if(!tools.hidden)place()},{capture:true,signal});
    function refuse(){
      tools.replaceChildren();tools.hidden=false;
      add(tools,'span','muted','请只选同一楼的正文，多楼请分次添加。');
      place();
    }
    function choose(post,start,end){
      const quote=canQuote(post);
      tools.replaceChildren();tools.hidden=false;
      const text=post.text.slice(start,end);
      add(tools,'span','','#'+post.floor+' · '+Array.from(text).length+' 字');
      if(quote)action(tools,'mi-ref-quote','引用到我的意见',()=>attach(post,start,end,true));
      action(tools,'mi-ref-mark','本页标记',()=>attach(post,start,end,false));
      if(!quote)add(tools,'span','muted','仅本页，不会提交');
      tools.onmousedown=e=>e.preventDefault();
      place();
    }
    function selectedText(){
      const s=document.getSelection();
      if(!active()||!s?.rangeCount||s.isCollapsed)return hide();
      const range=chosen=s.getRangeAt(0).cloneRange();
      const within=node=>(node.nodeType===1?node:node.parentElement)?.closest('.mi-reader-text');
      const body=within(range.startContainer),source=sources.get(body),post=source?.post;
      if(!post)return sources.has(within(range.endContainer))?refuse():hide();
      if(!body.contains(range.endContainer)){
        // A triple click, or a drag that ends below the text, runs past its end.
        const rest=range.cloneRange();
        rest.setStartAfter(body);
        if(rest.toString().trim())return refuse();
        range.setEnd(body,body.childNodes.length);
      }
      const before=range.cloneRange();
      before.selectNodeContents(body);before.setEnd(range.startContainer,range.startOffset);
      const from=before.toString().length,start=source.at+from,shown=postText(post);
      let text=range.toString();
      // The mark at the end of a shortened post is not part of it.
      if(body.hasAttribute('data-shortened')&&text.endsWith('…')&&from+text.length===body.textContent.length)
        text=text.slice(0,-1);
      const end=start+text.length;
      if(!text.trim()||!shown.startsWith(text,start))return hide();
      choose(post,rawOffset(post.text,start),rawOffset(post.text,end));
    }
    document.addEventListener('selectionchange',selectedText,{signal});
    function keyboard(post){
      if(!enabled())return;
      dialog=add(root,'dialog','mi-ref-dialog');
      dialog.setAttribute('aria-label','选择原文');
      add(dialog,'h3','','#'+post.floor+' · @'+post.username);
      add(dialog,'p','muted','选中原文，或用 Shift 加方向键选择。');
      const area=add(dialog,'textarea','');
      // Chromium on macOS suppresses Shift+Arrow navigation in readonly
      // textareas. Keep native selection and prevent changes to the source.
      area.setAttribute('aria-readonly','true');area.setAttribute('aria-label','选段原文');
      area.spellcheck=false;area.inputMode='none';area.value=post.text;
      const original=area.value;
      area.onbeforeinput=e=>e.preventDefault();
      area.oninput=()=>{area.value=original};
      const quote=canQuote(post);
      // The textarea exposes each CRLF as a single line break.
      function offset(n){
        for(const match of post.text.matchAll(/\r\n/g)){
          if(match.index>=n)break;
          n++;
        }
        return n;
      }
      const select=()=>{if(area.value===original)attach(post,offset(area.selectionStart),offset(area.selectionEnd),quote)};
      add(dialog,'p','mi-ref-notice').setAttribute('role','alert');
      action(dialog,quote?'mi-ref-quote':'mi-ref-mark',quote?'引用到我的意见':'仅本页标记',select);
      action(dialog,'mi-read-link','取消',()=>dialog.close());
      dialog.onclose=event=>event.currentTarget.remove();
      dialog.showModal();area.focus();area.setSelectionRange(0,0);area.scrollTop=0;
    }
    // A part of a post is shown from its own start.
    function source(body,post,line,at=0){
      if(post.restricted||post.partial||!post.text||!post.username||!hash(post.revision)||!post.post_id)return;
      sources.set(body,{post,at});
      if(line)action(line,'mi-read-link mi-ref-select','选段',()=>keyboard(post));
    }
    function patch(){
      if(!draft||!writable||!enabled()||conflict){
        feedback('请先核对本项尚未提交的引用。');return null;
      }
      const refs=[],confirmations=[];
      for(const row of rows){
        const ref=rowData(row);
        if(ref?.status==='outdated'){
          feedback('原文已改，请核对并改引当前原文，或移除旧选段。');return null;
        }
        if(!valid(ref)||!['current','changed'].includes(ref.status)){
          feedback('有来源无法核实，请先移除或重新选取。');return null;
        }
        const ack=ref.status==='changed'?(ref.confirmed?ref.current_revision:checks.get(row)):null;
        if(ref.status==='changed'&&(!hash(ack)||ack!==ref.current_revision)){
          feedback('原文已改，请核对后再保留原引文。');return null;
        }
        refs.push(locator(ref));confirmations.push(ack);
      }
      submitted.set(refs,{id,draft:JSON.stringify(draft)});
      return {reference_context:token,references:refs,
        ...(confirmations.some(Boolean)?{reference_confirmations:confirmations}:{})};
    }
    // Only positions are kept across navigation. Resolve draft excerpts afresh.
    async function restore(){
      if(!conflict&&draft){
        for(const [i,revision] of draft.confirmed||[]){
          if(own[i]?.status==='changed'&&own[i].current_revision===revision)checks.set(i,revision);
        }
        for(const ref of rows){
          if(Number.isInteger(ref)||!valid(ref))continue;
          let post=posts.get(ref.floor);
          if(!post){
            try{post=(await get({floor:ref.floor})).posts[0]}
            catch(error){if(!active()||error.status!==404&&!survives(error,false))return}
          }
          if(!active())return;
          if(!canQuote(post)||post.floor!==ref.floor||post.post_id!==ref.post_id)continue;
          if(post.revision===ref.revision){
            const text=Array.from(post.text).slice(ref.start,ref.end);
            if(text.length===ref.end-ref.start)resolved.set(ref,{...ref,text:text.join(''),username:post.username,status:'current'});
          }else{
            try{
              const page=await get({floor:ref.floor,revision:ref.revision});
              if(!active())return;
              const old=page.posts[0];
              if(page.stale||page.posts.length!==1||old.restricted||old.partial||!old.text||
                 old.floor!==ref.floor||old.post_id!==ref.post_id||old.revision!==ref.revision||
                 old.current_revision!==post.revision)continue;
              const part=Array.from(old.text).slice(ref.start,ref.end);
              if(part.length!==ref.end-ref.start)continue;
              const text=part.join('');
              resolved.set(ref,{...ref,text,username:old.username,status:'outdated',
                next:locate(post,text),currentText:post.text});
            }catch(error){if(!active()||error.status!==404&&!survives(error,false))return}
          }
        }
      }
      render();
    }
    restore();
    return {source,patch,discard};
  }
  return {mount,key,pending:id=>Boolean(read(id)),drop:id=>id&&write(id,null),saved,entries,any:()=>keys().length>0,
    clear(){for(const id of keys())write(id,null)}};
})();
